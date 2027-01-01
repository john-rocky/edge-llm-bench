"""Read the bench lists, choose columns and edit one entry at a time."""

import argparse
import csv
import difflib
import hashlib
import json
import os
import re
import sys
import unicodedata
from collections import namedtuple
from contextlib import contextmanager
from datetime import datetime
from decimal import Context, Decimal
from fnmatch import fnmatchcase
from itertools import product
from pathlib import Path
from tempfile import NamedTemporaryFile

if __package__:
    from . import engines, fields
    from .page.contract import digits_error
else:
    import engines
    import fields
    from page.contract import digits_error

_HERE = Path(__file__).resolve().parent
Column = namedtuple("Column", "id label listed facts")
# Key fields and other required fields. Extra lists have a single id.
_BY_ID = ("id", {})
_LISTS = {
    **dict.fromkeys("models tasks machines processors measures views asides".split(), ("id", {"label": str})),
    "nights": ("id", {"machine": (str, list), "when": dict, "days": (int,)}),
    "platforms": ("machine setting", {"value": object}),
    "withheld": ("id", {"machine": str, "tasks": list, "measures": list, "unless": dict, "says": str}),
    "files": ("id", {"model": str, "kind": str, "from": str}),
    "runtimes": ("id", {"label": str, "kinds": list}),
    "facts": ("id", {"label": str, "apart": bool}),
    "usuals": ("fact runtime machine", {"usual": object}),
    "columns": ("id", {"label": str, "when": dict}),
    "widths": ("machine processor measure task", {"percent": (int, float)}),
    "answers": ("mark", {"ok": bool}),
    "reasons": ("machine processor runtime model", {"text": str}),
    "releases": ("runtime release", {}),
    "standards": ("runtime machine", {"release": str}),
    "packages": ("runtime release", {}),
    "sets": ("set", {}),
    "options": ("id", {"value": object}),
    "notes": ("title", {"text": str}),
    "words": ("text", {"place": str}),
    "short_names": ("runtime release", {"label": str}),
    "forms": ("id", dict.fromkeys("runtime machine processor model task release file measure says".split(), str)),
    "cautions": ("id", {"fact": str, "says": str}),
    "bounds": ("id", {"launch": str, "measure": str, "because": str}),
    "repairs": ("id", {"moved": bool}),
}

# Keep unknown fields for extensions, but name each once in the notes in case it is a typo.
_EXTRA = {
    "nights": "set trial except_machines",
    "models": "base also link about chat thinking",
    "files": "mark also revision bytes facts make_up told_by with first_on beside_on made_for public about label mark_of",
    "facts": "words usual about",
    "usuals": "about",
    "columns": "under about",
    "machines": "also kind launches planned replies rest keep_free_gb complete public threads before chip behind defaults max_file_bytes",
    "tasks": "says answer numbers prompt tokens version about",
    "measures": "digits",
    "asides": "views compare when measures also_at alters wrong spoiled order machine",
    "withheld": "runtime reply",
    "widths": "least",
    "releases": "day order label",
    "standards": "processor program since",
    "packages": "packages pip state day published_at range settled_at commits Package.resolved sha256 ort_sha256",
    "sets": "conditions purpose",
    "publishers": "",
    "notes": "link table about",
    "words": "about letter",
    "short_names": "program about",
    "forms": "times build about other name",
    "answers": f"text uncompared {fields.COUNT} {fields.AGAINST}",
    "cautions": "unknown percent wide machine processor runtime task measure reply bytes about",
    "bounds": "low high times estimated settle with for takes about",
    "repairs": "about",
}
_LISTS = dict.fromkeys(_EXTRA, _BY_ID) | _LISTS
_KNOWN = {name: set(key.split()) | needed.keys() | set(_EXTRA.get(name, "").split()) | {"out"}
          for name, (key, needed) in _LISTS.items()}
# As for other extensions, the shipped rows supply the field names.
_LISTS.update(dict.fromkeys("together allowances swings today_names watched ways".split(), _BY_ID))
_KNOWN["runtimes"].update(engines.FIELDS)
_KNOWN["programs"] = {*engines.PROGRAM, *engines.OVERRIDES, "build", "builds"}
_KNOWN["builds"] = set(engines.OF_A_BUILD)

KINDS = {"mac": "Mac", "linux": "Linux", "windows": "Windows", "android": "Android", "ios": "iPhone"}
MACHINES = tuple(KINDS.values())

def system_file():
    path = _HERE.parent / "methodology/device-systems.tsv"
    if not path.is_file() and os.environ.get("BENCH_SOURCE"):
        path = Path(os.environ["BENCH_SOURCE"]) / "methodology/device-systems.tsv"
    if not path.is_file():
        raise FileNotFoundError("Missing methodology/device-systems.tsv")
    return path


def system_builds():
    """Keep every Apple build. The same version can cover both tests and releases."""
    builds = {}
    with system_file().open(encoding="utf-8", newline="") as stream:
        for r in csv.DictReader(stream, delimiter="\t"):
            if r["platform"] in ("ios", "mac", "ipados") and r["os_build"]:
                builds.setdefault((r["device"], r["os_version"]), set()).add(r["os_build"])
    return builds


def width(widths, machine, processor, measure, task):
    choices = [machine["id"]]
    if machine.get("kind"): choices.append("kind:" + machine["kind"])
    keys = product(choices + ["*"], (processor, "*"), (measure, "*"), (task, "*"))
    return next((widths[k] for k in keys if k in widths), {})


def is_here(place, machine, kind, processor, runtime=None):
    """A file's runtime names the program itself, even where several share a column."""
    return (place.get("machine", "*") in ("*", machine, f"kind:{kind}") and place.get("processor", "*") in ("*", processor)
            and ("runtime" not in place or runtime in engines.choices(place["runtime"])))

def stands_beside(file, *here):
    """Whether this file is here only to be measured in turns with the one that goes first."""
    return any(is_here(p, *here) for p in file.get("beside_on", [])) and not any(is_here(p, *here) for p in file.get("first_on", []))

def machine_id(lists, name):
    machines = lists.get("machines", {})
    if name in machines: return name
    return next((k for k, m in machines.items() if name in m.get("also", [])), name)

def platform_settings(lists, machine, kind):
    """A machine can override any one of the defaults for its kind."""
    rows = (lists or {}).get("platforms", {})
    if isinstance(rows, dict): rows = rows.values()
    return {r["setting"]: r["value"] for place in (f"kind:{kind}", machine) for r in rows if r["machine"] == place}


def check_start_before(value, kind):
    if kind in ("Android", "iPhone"):
        raise ValueError("Use start_before on a computer only. It cannot be used on a phone.")
    if value != "same":
        raise ValueError('Give start_before the value "same".')


def platform_kind(kind):
    return {"macOS": "Mac", "iOS": "iPhone"}.get(kind, kind)


def first_text(lists, machine, kind, task):
    """Use the same prompt clock for the measurements and their headings."""
    if not isinstance(task, str) or task.startswith("native-benchmark-"):
        return False
    tasks = (lists or {}).get("tasks", {})
    options = platform_settings(lists, machine, kind)
    return (any(fnmatchcase(task, pattern) for pattern in options.get("first_text", ()))
            and not any(t.get("id") == task and t.get("family") == "native"
                        for t in (tasks.values() if isinstance(tasks, dict) else tasks)))


def made_elsewhere(file, machine, kind, processor, runtime=None):
    """The other processors, or on this processor the other programs, that the file was made for.
    Its places on this machine decide, and where the page names none there, all its places do."""
    places = file.get("made_for", [])
    here = [p for p in places if p.get("machine", "*") in ("*", machine, f"kind:{kind}")] or places
    fits = {"*", processor, "gpu" if processor == "igpu" else processor}
    same = [p for p in here if p.get("processor", "*") in fits]
    if not same:
        return tuple(dict.fromkeys(p["processor"] for p in here))
    if any("runtime" not in p or runtime in engines.choices(p["runtime"]) for p in same):
        return ()
    return tuple(dict.fromkeys(r for p in same for r in engines.choices(p["runtime"])))

def made_for_words(lists, names):
    runtimes, processors = lists.get("runtimes", {}), lists.get("processors", {})
    return " or ".join(runtimes[n]["label"] if n in runtimes else "the " + processors.get(n, {}).get("label", n) for n in names)

def left_out(file, machine, kind, processor, runtime=None):
    """Only an explicit choice of this program can override the file's own places."""
    if runtime and any("runtime" in p and is_here(p, machine, kind, processor, runtime) for p in file.get("first_on", [])):
        return ()
    return made_elsewhere(file, machine, kind, processor, runtime)

def field_notes(name, row, at, unknown, source="", used=frozenset()):
    """Keep the original row. Only the engine checker needs a copy without extensions."""
    def check(section, obj, label, also=frozenset()):
        if not isinstance(obj, dict):
            return obj
        known = _KNOWN.get(section, set()) | also
        extra = obj.keys() - known
        for key in sorted(extra):
            where = at
            if source and (match := re.search(re.escape(json.dumps(key)) + r"\s*:", source)):
                where = at.rsplit(":", 1)[0] + ":" + str(1 + source.count("\n", 0, match.start()))
            near = difflib.get_close_matches(key, known, 1)
            hint = f" Did you mean {near[0]!r}?" if near else ""
            unknown.setdefault((section, key), f"{where}: {label} has no field {key!r}. It is kept.{hint}")
        return {k: v for k, v in obj.items() if k in known} if extra else obj

    if name not in _KNOWN and not used:
        return row
    checked = check(name, row, name, used)
    if name == "runtimes" and isinstance(row, dict) and isinstance(row.get("programs"), dict):
        programs = {key: check("programs", obj, f"runtimes.programs.{key}") for key, obj in row["programs"].items()}
        for key, obj in programs.items():
            if isinstance(obj, dict) and isinstance(obj.get("builds"), dict):
                programs[key] = dict(obj, builds={k: check("builds", b, f"runtimes.programs.{key}.builds.{k}") for k, b in obj["builds"].items()})
        checked = dict(checked, programs=programs)
    return checked

def mine_notes(lists):
    prefix = str(_mine()) + os.sep
    return (note for note in dict.fromkeys(lists.notes) if note.startswith(prefix))

class BrokenList(ValueError):
    """A line that is no JSON object, or two lines with one key in one folder."""

def _mine():
    return Path(os.environ.get("BENCH_MINE", _HERE.parent / "mine" / "lists"))

def layers(*extra):
    """The repository's lists, the user's own, and any more: each lies over those before it. Every command reads these."""
    return [_HERE / "lists", _mine(), *map(Path, extra)]

def release_text(name):
    """How a release is compared: v0.21.0 and 0.21.0 are the same one, and so are v0.22.0-rc1 and 0.22.0-rc1.
    b13368 and b13368-snapdragon are two, and v0.19.1-qnn247 and 0.19.1-qnn247 as well: nobody numbered those builds."""
    return re.sub(r"(?i)^v(?=\d+(\.\d+)*([._-]?(rc|a|b|c|alpha|beta|dev|pre|preview|nightly)[._-]?\d*)*$)", "", str(name or ""))

def catalog(lists, name):
    """Only entries that have a column of their own appear in the runtime catalog."""
    items = lists.get(name, {})
    if name == "runtimes":
        return {key: entry for key, entry in items.items() if "runtime" not in entry}
    return dict(items)


def release_id(lists, runtime):
    entry = lists.get("runtimes", {}).get(runtime, {})
    return runtime if entry.get("optional") else entry.get("runtime", runtime)


def release_of(lists, runtime, text):
    """(release, build) that a text means, for comparing. A publisher or an old record can write the build into it."""
    column = release_id(lists, runtime)
    if "runtime" in lists.get("runtimes", {}).get(runtime, {}):
        line = lists.get("releases", {}).get((column, text), {})
        if line.get("order"): text = line.get("label", text)
    for line in lists.get("runtimes", {}).get(column, {}).get("release_texts", ()):
        if match := re.fullmatch(line["names"], str(text or "")):
            return release_text(match[1]), line["build"]
    return release_text(text), None

def package_names(entry, record=None):
    """The engine first, then the packages that run it."""
    names = next((names for spec in entry.get("programs", {}).values()
                  if len(names := engines.packages(spec)) > 1), ())
    if record and entry.get("counted_apart") and record.get("program") not in set(names).intersection(entry["counted_apart"]):
        return ()
    return names

def program_entry(entries, record):
    program = entries.get(record.get("program"))
    if program and program.get("runtime") and program["runtime"] == record.get("runtime"): return program
    return entries.get(record.get("runtime"), {})

def package_release(lists, record):
    """Match the numbered build to the original app's companion commit and engine label."""
    if record.get("program") != "mlx-swift": return
    tag = record.get("release")
    pair = lists.get("packages", {}).get(("mlx-swift", tag))
    if pair and pair.get("packages") == record.get("packages") and "commits" in pair:
        line = lists.get("releases", {}).get((record["runtime"], pair["commits"]["mlx-swift-lm"]))
        if line and line.get("order") and line.get("label") == tag: return line

def release_line(lists, x):
    line = lists.get("releases", {}).get((x.get("runtime"), x.get("release")), {})
    if x.get("program") == "mlx-swift" and x.get("commits") and "day" in line:
        return dict(line, day=x.get("release_day"))
    return line

def package_set(lists, record):
    """Only listed packages, in the order of the runtime entry."""
    entry = program_entry(lists.get("runtimes", {}), record)
    found = record.get("packages")
    return {p: found[p] for p in package_names(entry, record) if p in found} if isinstance(found, dict) else {}

def _value(v):
    v = int(v) if isinstance(v, float) and v.is_integer() else v
    return str(v).lower() if isinstance(v, (int, float)) else v

def _signature(facts):
    return json.dumps({k: _value(v) for k, v in facts.items()}, sort_keys=True, separators=(",", ":"))

def _names(values):
    return isinstance(values, list) and all(isinstance(v, str) and v for v in values)

def _fields(row, needed, name=None):
    for field, kind in needed.items():
        v = row.get(field)
        valid = type(v) in kind if isinstance(kind, tuple) else isinstance(v, kind)
        if not valid or v is None or (kind is str and not v):
            word = "invalid" if field in row else "missing"
            use = {str: "text", list: "a list", dict: "an object", bool: "true or false",
                   object: "a value", (int, float): "a number", (int,): "a whole number", (str, list): "a name or list"}
            if name == "packages":
                raise ValueError(f'Give "{field}" {use[kind]}.')
            raise ValueError(f'{word} {field}. Give "{field}" {use[kind]}.')

def _check_key(name, key):
    """What the page and the commands need of an id, and no more: a machine's own name may hold a comma and spaces."""
    if any(unicodedata.category(c) == "Cc" for part in (key if isinstance(key, tuple) else [key]) for c in part):
        raise ValueError(f"invalid id {key!r}. Take out the control character.")
    if key == "*" and name in ("machines", "processors", "tasks", "runtimes", "measures"):
        raise ValueError('invalid id "*", which stands for every one. Give a name.')
    if name == "processors" and re.search(r"\s", key):
        raise ValueError(f"invalid id {key!r}. Take out the space.")
    if name == "runtimes" and "~" in key:
        raise ValueError(f"invalid id {key!r}. Take out the ~.")

def _text(value):
    return isinstance(value, str)

# Every option that a program reads, the kind of its value and how to say it. A wrong one could show what is not public.
_OPTIONS = {
    "across": (_names, 'a list of facts such as ["bits"], or []'),
    "fastest_by": (lambda v: v in ("time", "measure", "reply"), '"time", "measure" or "reply"'),
    "orders": (lambda v: isinstance(v, bool), "true or false"),
    "bounds_asked": (_names, 'a list of measures such as ["ttft_ms"], or []'),
    "inside": (lambda v: isinstance(v, bool), "true or false"),
    "links": (lambda v: isinstance(v, list) and all(isinstance(x, dict) and _text(x.get("label")) and _text(x.get("link")) for x in v),
              'a list such as [{"label": "How this is measured", "link": "https:..."}]'),
    **dict.fromkeys(("title", "legend", "source_base"), (_text, "text")),
}

def _check_option(row):
    if row["id"] not in _OPTIONS:
        raise BrokenList(f'{row["id"]!r} is no option. Use one of {", ".join(_OPTIONS)}.')
    fits, kind = _OPTIONS[row["id"]]
    if not fits(row["value"]):
        raise BrokenList(f'{row["id"]} is {json.dumps(row["value"])}. Give {kind}.')

def check_chat(chat):
    forms = {"plain": chat} if isinstance(chat, str) else chat
    if not isinstance(forms, dict) or not forms:
        raise ValueError('invalid chat. Give text with {prompt} or an object with "plain" or "thinking".')
    for key, text in forms.items():
        if key not in ("plain", "thinking"):
            raise ValueError(f'unknown chat form {key!r}. Use "plain" or "thinking".')
        if not isinstance(text, str) or text.count("{prompt}") != 1:
            raise ValueError('invalid chat. Put {prompt} exactly once in each text.')

def check_thinking(value):
    if not isinstance(value, dict) or not value:
        raise ValueError('invalid thinking. Give what the model does by itself, what it is told, or both: {"itself": true, "say": false}.')
    if other := next((k for k in value if k not in ("itself", "say")), None):
        raise ValueError(f'unknown field {other!r} in thinking. Use "itself" or "say".')
    if not isinstance(value.get("itself", True), bool):
        raise ValueError('invalid itself in thinking. Give true where the model thinks when nobody says anything, else false.')
    say = value.get("say", True)
    if not isinstance(say, (bool, dict)) or say == {}:
        raise ValueError('invalid say in thinking. Give true, false or an object of runtimes, each with true or false.')
    if isinstance(say, dict) and (wrong := next((k for k, v in say.items() if not isinstance(v, bool)), None)) is not None:
        raise ValueError(f'invalid say in thinking. Give {wrong!r} true or false.')

def told_about_thinking(model, runtime, column=None):
    """What a runtime is told about thinking when nobody asks for anything: true, false, or None for nothing. model: its line."""
    say = model.get("thinking", {}).get("say")
    return say.get(runtime, say.get(column)) if isinstance(say, dict) else say

def _check(name, row, needed):
    _fields(row, needed, name)
    if name == "withheld":
        if extra := row.keys() - _KNOWN[name]:
            raise ValueError(f"Unknown field {min(extra)!r} in withheld.")
        if not row["says"].strip():
            raise ValueError("Give says a sentence for the details.")
        if "reply" in row and row["reply"] not in ("first", "later"):
            raise ValueError("Give reply first or later, or omit it for both.")
        if "runtime" in row:
            _fields(row, {"runtime": str})
        for field in ("tasks", "measures"):
            if not row[field] or not _names(row[field]) or not all(v.strip() for v in row[field]):
                raise ValueError(f"Give {field} a nonempty list of names.")
        if len(row["unless"]) != 1 or not all(k.strip() and v != [] and all(type(x) in (str, bool, int, float) for x in (v if type(v) is list else [v]))
                                               for k, v in row["unless"].items()):
            raise ValueError('Give unless one field and its value or a list of values, such as {"reply_wait":0.2}.')
    if name == "platforms":
        setting, value = row["setting"], row["value"]
        if row["machine"].startswith("kind:") and row["machine"][5:] not in MACHINES:
            raise ValueError("Give a machine id or a kind such as kind:Mac.")
        if setting == "reply_wait":
            if type(value) not in (int, float) or not 0 <= value <= 86400:
                raise ValueError("Give reply_wait in seconds from 0 to 86400.")
        elif setting == "first_text":
            if not _names(value): raise ValueError("Give first_text a list of task names or patterns.")
        elif setting == "keep_litert":
            if type(value) is not bool: raise ValueError("Give keep_litert true or false.")
        elif setting == "start_before":
            check_start_before(value, row["machine"][5:] if row["machine"].startswith("kind:") else None)
        else:
            raise ValueError("Use reply_wait, first_text, keep_litert or start_before.")
    if name == "answers": _fields(row, {k: str for k in (fields.COUNT, fields.AGAINST) if k in row}, name)
    if name == "nights":
        if extra := row.keys() - _KNOWN[name]:
            raise ValueError(f"unknown field {min(extra)!r}.")
        if row["days"] < 1 or type(row.get("trial", False)) is not bool:
            raise ValueError("Give positive days and true or false for trial.")
        if not row["machine"] or not _names(engines.choices(row["machine"])):
            raise ValueError("Give a machine or kind.")
        if not _names(row.get("except_machines", [])):
            raise ValueError("Give a list of machine IDs in except_machines.")
        for field in ("model", "processor", "task", "bits"):
            if field not in row["when"]:
                raise ValueError(f"missing {field} in when.")
    if name == "packages" and "state" not in row:
        _fields(row, {"packages": dict, "pip": str}, name)
        versions = row["packages"]
        if len(versions) < 2 or not all(isinstance(v, str) and re.fullmatch(r"\d[\w.+!-]*", v)
                                        for v in [row["pip"], *versions.values()]):
            raise ValueError("Give a version for pip and each package.")
    if name == "machines" and (type(row.get("replies", 1)) is not int or row.get("replies", 1) < 1):
        raise ValueError('invalid replies. Give a positive whole number such as "replies": 2.')
    if name == "machines" and (type(row.get("max_file_bytes", 1)) is not int or row.get("max_file_bytes", 1) < 1):
        raise ValueError("invalid max_file_bytes. Give a positive whole number.")
    if name == "machines" and not (type(row.get("rest", 0)) in (int, float) and 0 <= row.get("rest", 0) < float("inf")):
        raise ValueError('invalid rest. Give the seconds between two launches, such as "rest": 30.')
    if name == "machines" and "keep_free_gb" in row:
        gb = row["keep_free_gb"]
        if type(gb) not in (int, float) or not 2 <= gb <= 10**6:
            raise ValueError("invalid keep_free_gb. Give a number from 2 to 1000000.")
    if name == "runtimes":
        if not row["kinds"] or not _names(row["kinds"]):
            raise ValueError('invalid kinds. Supply a list of kind names.')
        if row.get("runner") != "matrix" and not (
                row.get("run") and _names(row["run"]) and isinstance(row.get("reads"), dict)):
            raise ValueError('invalid runtime command. Add "runner":"matrix" or both "run" and "reads".')
        if not _names(row.get("counted_apart", [])):
            raise ValueError('invalid counted_apart. Supply the names of programs that count their releases by themselves, such as ["mlx-lm", "mlx-swift"].')
    if name == "files":
        if "mark_of" in row and (row["kind"] != "coreai" or row["mark_of"] != "main.mlirb"
                                 or not re.fullmatch("sha256:[a-f0-9]{64}", str(row.get("mark")))):
            raise ValueError("Use mark_of with main.mlirb and its SHA-256 for a Core AI bundle.")
        if not isinstance(row.get("facts", {}), dict):
            raise ValueError('invalid facts. Supply an object of fact names and values.')
        if not (isinstance(row.get("mark", "-"), str) and row.get("mark", "-")):
            raise ValueError('invalid mark. Give "mark" text.')
        if not re.fullmatch(r"sha256:[0-9a-f]{64}|rev:[^/\s]+/[^@]+@.+|name:.+", row.get("mark", "name:-")):
            raise ValueError(f'invalid mark {row["mark"]!r}. Use sha256: with all 64 digits, rev:ORG/REPO@REVISION or name:ORG/REPO/PATH.')
        if not (isinstance(row.get("with", {}), dict) and _names(list(row.get("with", {}).values()))):
            raise ValueError('invalid with. Supply an object of names and places.')
    if name == "tasks" and not isinstance(row.get("answer", True), bool):
        raise ValueError("invalid answer. Give true, or false for a task whose reply nobody reads.")
    if name == "tasks" and not _names(row.get("numbers", [])):
        raise ValueError('invalid numbers. Supply a list of measures such as ["decode_tps"].')
    if name == "tasks" and row.get("says") is not None:
        try:
            re.compile(row["says"])
        except (re.error, TypeError) as error:
            raise ValueError(f'invalid says ({error}). Give an expression that every right reply holds, such as "phone|cloud".')
    also = row.get("also", {} if name == "runtimes" else [])
    if not (isinstance(also, dict) if name == "runtimes" else _names(also)):
        raise ValueError('invalid also. Supply ' + ("an object of names." if name == "runtimes" else "a list of names."))
    if name == "models" and not isinstance(row.get("base", ""), str):
        raise ValueError('invalid base. Give "base" text such as "ORG/NAME".')
    if name == "models" and "chat" in row:
        check_chat(row["chat"])
    if name == "models" and "thinking" in row:
        check_thinking(row["thinking"])
    if name == "facts":
        words = row.get("words", "")
        if not (isinstance(words, str) or isinstance(words, dict) and _names(list(words.values()))):
            raise ValueError('invalid words. Use text such as "{value}", or an object with a text for each value and "*" for the others.')
    if name == "options":
        _check_option(row)
    if name == "words":
        if row["place"] not in ("details", "head"):
            raise ValueError(f'invalid place {row["place"]!r}. Use "details", or "head" for the head of the table.')
        if "letter" in row and (row["letter"] is not True or row["place"] != "head"):
            raise ValueError('invalid letter. Use "letter":true only with "place":"head".')
    if name == "notes" and not isinstance(row.get("link", ""), str):
        raise ValueError('invalid link. Give "link" text such as "https://example.org/".')
    if name == "forms": fields.check_form_values(row)
    if name == "cautions":
        for key, without in (("percent", "Leave it out for a word alone"), ("wide", "It stands for percent where one side was measured before a repair")):
            if not ((lead := row.get(key, 0)) is None or type(lead) in (int, float) and lead >= 0):
                raise ValueError(f'invalid {key}. Give a number, or null where no lead is large enough. {without}.')
        if type(row.get("bytes", 1)) is not int or row.get("bytes", 1) < 1:
            raise ValueError('invalid bytes. Give a whole number such as 1000000000.')
        if wrong := next((k for k in ("unknown", "reply", *_PLACES) if not isinstance(row.get(k, "*"), str)), None):
            raise ValueError(f'invalid {wrong}. Give "{wrong}" text.')
        if row.get("reply", "*") not in _REPLIES:
            raise ValueError(f'invalid reply {row["reply"]!r}. Use one of {", ".join(_REPLIES)}.')
    if name == "machines" and not re.search(r"\w", row.get("chip", "x") if isinstance(row.get("chip", "x"), str) else ""):
        raise ValueError('invalid chip. Give the name that the machine itself has for its chip, such as "SM8850".')
    if name == "bounds":
        low, high = row.get("low"), row.get("high")
        if not all(end is None or type(end) in (int, float) for end in (low, high)) or low is high is None or None not in (low, high) and low > high:
            raise ValueError('invalid ends. Give "low", "high" or both as numbers. null = nobody knows how far it goes on that side.')
        if wrong := next((k for k in ("settle", "with") if not _text(row.get(k) or "")), None):
            raise ValueError(f'invalid {wrong}. Give "{wrong}" text.')
        if row.get("for", "best") not in ("best", "order"):
            raise ValueError(f'invalid for {row["for"]!r}. Use "best" or "order".')
        if row.get("takes") not in (None, "mark", "weak mark"):
            raise ValueError(f'invalid takes {row["takes"]!r}. Use "mark" or "weak mark", or leave it out for a sentence alone.')
        if "times" in row and (type(row["times"]) not in (int, float) or row["times"] <= 0):
            raise ValueError(f'invalid times {row["times"]!r}. Give how many times its value the number would be, such as 1.04.')
        if not isinstance(row.get("estimated", False), bool):
            raise ValueError('invalid estimated. Give true where it was worked out with the ratio of another run.')
    if name == "asides":
        if "machine" in row and (not row["machine"] or not _names(engines.choices(row["machine"]))):
            raise ValueError("invalid machine. Give a machine or kind, or a list of them.")
        if row["id"].count("*") > 1:
            raise ValueError(f'invalid id {row["id"]!r}. One * may stand for any text.')
        parts = row["when"] if isinstance(row.get("when"), list) else [row.get("when", {"": 0})]
        if not parts or not all(isinstance(part, dict) and part for part in parts):
            raise ValueError('invalid when. Provide a condition such as {"state.before.others": true} or a list of conditions. Match every field in any one condition. Measure restrictions still apply.')
        if not isinstance(row.get("order", []), list) or not all(map(_entry, row.get("order", []))):
            raise ValueError('invalid order. List the conditions that prevent a ranking, for example [{"as": "behind", "percent": 10}]. Use [{}] to prevent a ranking at any margin.')
        if "measures" in row and not (row["measures"] and _names(row["measures"])):
            raise ValueError('invalid measures. Supply a list such as ["decode_tps"], or leave it out for all.')
        if not isinstance(row.get("wrong", False), bool):
            raise ValueError('invalid wrong. Give true where the value itself is wrong.')
        if "also_at" in row and not (row["also_at"] and _names(row["also_at"]) and "measures" in row):
            raise ValueError("invalid also_at. Give the ids of further measures of a line that has measures.")
        if "alters" in row and not (row["alters"] and _names(row["alters"])):
            raise ValueError("invalid alters. Give the ids of the measures that the older way changed, or leave it out for all.")
        if not isinstance(row.get("spoiled", False), bool):
            raise ValueError('invalid spoiled. Give true where the reply itself went wrong.')
        if row.get("wrong") and row.get("compare"):
            raise ValueError('invalid compare. A value that is wrong is compared with nothing: give false.')
    if name == "notes" and "table" in row:
        table = row["table"] if isinstance(row["table"], dict) else {}
        if not ("machine" in table or {"kind", "one_day"} <= table.keys()) or not isinstance(table.get("one_day", False), bool) or not all(
                table[k] and _names(table[k]) for k in ("kind", "machine") if k in table):
            raise ValueError('invalid table. Use {"kind": ["Android"], "one_day": false} or {"machine": ["my-machine"]}.')
    if name == "measures":
        if problem := digits_error(row):
            raise ValueError(problem)
        if not isinstance(row.get("between", True), bool):
            raise ValueError('invalid between. Give true, or false for a measure that is not compared between runtimes.')

_PLACES = ("machine", "processor", "runtime", "task", "measure")
_REPLIES = ("first", "later", "after start-up", "*")

def _entry(entry):
    """Validate a ranking restriction. The parent note supplies its label."""
    amounts = all(type(entry[k]) in (int, float) and entry[k] > 0 for k in ("percent", "times") if k in entry) if isinstance(entry, dict) else False
    return (amounts and entry.keys() <= {"as", "percent", "times", "measures", "against"} and entry.get("as", "ahead") in ("ahead", "behind")
            and (_names(entry["measures"]) and bool(entry["measures"]) if "measures" in entry else True) and isinstance(entry.get("against", {}), dict))

def _references(name, row):
    if name == "withheld":
        if row["machine"] not in [f"kind:{kind}" for kind in MACHINES]:
            yield "machines", row["machine"]
        if "runtime" in row: yield "runtimes", row["runtime"]
        yield from (("measures", m) for m in row["measures"])
    if name == "nights":
        for key in engines.choices(row["machine"]):
            if key not in [f"kind:{kind}" for kind in MACHINES]: yield "machines", key
        for key in row.get("except_machines", []): yield "machines", key
        for field in ("model", "processor", "task", "runtime", "file"):
            for key in engines.choices(row["when"].get(field, [])): yield field + "s", key
    if name in ("cautions", "forms"):
        yield from ((k + "s", row[k]) for k in _PLACES if row.get(k, "*") != "*" and not (k == "machine" and row[k] in [f"kind:{kind}" for kind in MACHINES]))
    if name == "asides":
        yield from (("machines", m) for m in engines.choices(row.get("machine", "*")) if m not in ("*", *(f"kind:{kind}" for kind in MACHINES)))
        yield from (("measures", k) for part in (row, *row.get("order", [])) for k in (*part.get("measures", []), *part.get("also_at", []), *part.get("alters", [])))
    if name == "files" or name == "forms" and row["model"] != "*":
        yield "models", row["model"]
    if name == "tasks":
        yield from (("measures", k) for k in row.get("numbers", []))
    if name == "notes" and "table" in row:
        yield from (("machines", k) for k in row["table"].get("machine", []))
    if name in ("columns", "files"):
        yield from (("facts", k) for k in row.get("when" if name == "columns" else "facts", {}))
    elif name == "bounds":
        yield "measures", row["measure"]
    else:
        for field in _LISTS.get(name, _BY_ID)[0].split():
            if field + "s" in _LISTS and field + "s" != name and row[field] != "*":
                yield field + "s", row[field]

class Releases(dict):
    """The lines of `releases` as they are written, found by either spelling."""
    def __init__(self, rows):
        super().__init__(rows)
        self.written = {(runtime, release_text(name)): (runtime, name) for runtime, name in rows}

    def __missing__(self, key):
        written = self.written.get((key[0], release_text(key[1])), key)
        if written == key:
            raise KeyError(key)
        return self[written]

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key):
        return self.get(key) is not None

def swift_pins(text):
    """Only these fields identify a dependency. SwiftPM writes a manifest hash of its own."""
    pins = {}
    for pin in json.loads(text)["pins"]:
        name, state = pin["identity"], pin["state"]
        if name in pins or not re.fullmatch("[a-f0-9]{40}", state["revision"]):
            raise ValueError("Invalid or repeated package pin")
        pins[name] = pin.get("location"), state["revision"], state.get("version")
    return pins

def resolved_set(pair, text):
    pins = swift_pins(text)
    if "Package.resolved" in pair and pins != swift_pins(pair["Package.resolved"]): return
    versions = {}
    for name, tag in pair["packages"].items():
        _, commit, version = pins[name]
        if commit != pair["commits"][name] or version not in (None, tag): return
        versions[name] = version or tag
    return versions, {name:pins[name][1] for name in versions}

def can_extend(old, new):
    """A wait can end. A decision can only gain its first lock."""
    if "state" not in old: return "state" not in new and all(old.get(k) == new.get(k) for k in ("pip", "packages"))
    if old["state"] == "waiting": return True
    if old["state"] == "android":
        return old == new or "ort_sha256" not in old and old == {k:v for k,v in new.items() if k != "ort_sha256"}
    key = "Package.resolved"
    if {k:v for k,v in old.items() if k != key} != {k:v for k,v in new.items() if k != key}: return False
    try: return key not in old or key in new and swift_pins(old[key]) == swift_pins(new[key])
    except (ValueError, KeyError, TypeError, AttributeError): return False

def swift_line(line, names, pinned=False):
    def date(t):
        return datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ")
    try:
        tag = line["release"]
        if pinned:
            # A checkout between tags has a git describe and a commit day, no release timestamp.
            date(line["day"] + "T00:00:00Z")
            match = re.fullmatch(r"\d+\.\d+\.\d+(?:-\d+-g([a-f0-9]{7,40}))?", tag)
            if not match or line["state"] != "pinned": return False
            if not set(names) == line["packages"].keys() == line["commits"].keys(): return False
            if line["packages"][names[0]] != tag or not re.fullmatch(r"\d+\.\d+\.\d+", line["packages"][names[1]]): return False
            if not all(re.fullmatch("[a-f0-9]{40}", c) for c in line["commits"].values()): return False
            if not line["commits"][names[0]].startswith(match[1] or ""): return False
            return "Package.resolved" not in line or bool(resolved_set(line, line["Package.resolved"]))
        if not re.fullmatch(r"\d+\.\d+\.\d+", tag): return False
        times = line["published_at"]
        date(times[names[0]])
        if line["state"] in ("waiting", "passed"):
            return set(times) == {names[0]} and set(line) == {"runtime","release","state","published_at"}
        if line["state"] != "settled" or not engines.string(line["range"]): return False
        if not set(names) == times.keys() == line["packages"].keys() == line["commits"].keys(): return False
        if line["packages"][names[0]] != tag or not all(re.fullmatch(r"\d+\.\d+\.\d+", v) for v in line["packages"].values()): return False
        if not all(re.fullmatch("[a-f0-9]{40}", c) for c in line["commits"].values()): return False
        if "Package.resolved" in line and not resolved_set(line, line["Package.resolved"]): return False
        return date(line["settled_at"]) >= max(map(date, times.values()))
    except (ValueError, KeyError, TypeError, AttributeError):
        return False

class Lists(dict):
    def __init__(self):
        self.faults, self.notes, self.broken = [], [], []
        self.bad_standards, self.bad_forms, self.bad_packages = [], [], {}
        self._used = {}         # list name -> the fields that the repository's own lines have
        self._optional = {}     # a night may name a program hidden by a personal list
        self._locations, self._marks, self._uses, self._repositories = {}, {}, {}, {}
        self._private = {}      # a machine -> its last line, where that says "public": false
        self._spelled = {}      # a release -> the key of its first line, whatever a later line calls it

    def where(self, name, key):
        return self._locations[name, key]

    def file_of(self, mark):
        return self._marks.get(mark)

    def model_of(self, name):
        """The one model that a repository, a file or folder in it, or a name in "also" stands for."""
        parts = name.removeprefix("hf:").rstrip("/").split("/")
        for n in range(len(parts), 0, -1):
            if found := self._repositories.get("/".join(parts[:n])):
                return next(iter(found)) if len(found) == 1 else None

    def stands_behind(self, machine, shown):
        """The one of the shown machines that took the place of this one, or None: the last on the way from `behind` to `behind`."""
        return fields.stands_behind(self.get("machines", {}), machine, shown)

    def files_for(self, runtime, model=None):
        runtime = self["runtimes"][runtime] if isinstance(runtime, str) else runtime
        model = model["id"] if isinstance(model, dict) else model
        return [f for f in self.get("files", {}).values() if engines.accepts(runtime, f)
                and (model is None or model == f["model"])]

    def runtimes_for(self, file):
        file = self["files"][file] if isinstance(file, str) else file
        return [r for r in self.get("runtimes", {}).values() if engines.accepts(r, file)]

    def _load(self, path, data, name=None):
        single = not name and path.suffix == ".json"
        shipped = _HERE / "lists" in path.parents
        name = name or ("runtimes" if single else path.stem)
        rows = self.setdefault(name, {})
        fields, needed = _LISTS.get(name, _BY_ID)
        keys = dict.fromkeys(fields.split(), str)
        def reject(token):
            raise json.JSONDecodeError("Use a finite number", text, text.index(token))
        def number(token):
            return value if (value := float(token)) - value == 0 else reject(token)
        decoder = json.JSONDecoder(parse_constant=reject, parse_float=number)
        unknown = {}
        def failed(message, row=None, broken=True):
            if name == "packages" and path.parent == _mine():
                runtime = row.get("runtime") if isinstance(row, dict) else None
                self.bad_packages[message] = runtime if isinstance(runtime, str) else None
            elif broken:
                self.broken.append(message)
            self.faults.append(message)

        for n, line in enumerate([data] if single else data.splitlines(), 1):
            if not single and (not line.strip() or line.lstrip().startswith(b"#")):
                continue
            at = f"{path}:{n}"
            row = None
            try:
                text = line.decode("utf-8")
                row, end = decoder.raw_decode(text) if text.startswith("{") else (None, -1)
                if end != len(text):
                    row = decoder.decode(text)
                if not isinstance(row, dict):
                    raise BrokenList(f"column {len(text)-len(text.lstrip())+1} needs a JSON object. Use braces.")
                if name == "machines":
                    if type(row.get("public", True)) is not bool:
                        raise BrokenList('invalid public. Give "public": false for a machine that the page leaves out.')
                    self._private[str(row.get("id"))] = at if row.get("public") is False and row.get("out") is not True else None
                _fields(row, keys, name)
                key = key_of(name, row)
                if name == "releases":
                    key = self._spelled.setdefault((key[0], release_text(key[1])), key)
                if name == "packages":
                    key = key[0], release_text(key[1])
                    if key in rows and (name, key) not in self._local and not row.get("out"):
                        prior = rows[key][-1][1]
                        if prior.get("state") in ("settled", "passed") and row.get("state") == "waiting": continue
                        # The list that everybody has decides the smaller packages too. This computer builds the release once more.
                        if "Package.resolved" in prior and can_extend({k:v for k,v in row.items() if k != "Package.resolved"}, prior): continue
                    if row.get("out") or key in rows and not can_extend(rows[key][-1][1], row):
                        raise BrokenList(f"The packages and pip for {key!r} cannot be changed.")
                if single and key != path.stem:
                    raise ValueError(f'wrong runtime id. Use "id":"{path.stem}".')
                _check_key(name, key)
                ordered = name == "runtimes" and not single
                if name == "standards" and (name, key) in self._local:
                    # Keep both lines. Only places they both cover lose their move.
                    key = (*key, at)
                if (name, key) in self._local or (ordered and key in self._slots):
                    raise BrokenList(f"duplicate key {key!r}. Use a different key.")
                if ordered and len(row) == 1:
                    self._slots[key] = path, n
                    rows.setdefault(key, [])
                    continue
                self._local[name, key] = path, n, row
                if row.get("out") is True:
                    if old := rows.pop(key, None):
                        self.notes.append(f"{at}: removes {key!r} from {old[-1][0]}.")
                else:
                    if shipped and not single:
                        self._used.setdefault(name, set()).update(row)
                    field_notes(name, row, at, unknown, text if single else "", self._used.get(name, frozenset()))
                    _check(name, row, needed)
                    if name == "runtimes" and row.get("optional"): self._optional[key] = row
                    if name not in ("runtimes", "standards", "forms") and (twice := {row.get("mark"), row.get("id")} & set(row.get("also", []))):
                        row["also"] = [other for other in row["also"] if other not in twice]
                        self.faults.append(f'{at}: "also" repeats {twice.pop()!r}, which the line has already. Take it out of "also".')
                    rows.setdefault(key, []).append((at, row))
                continue
            except UnicodeDecodeError as e:
                n += line[:e.start].count(b"\n")
                failed(f"{path}:{n}: invalid text. Save as UTF-8.")
            except json.JSONDecodeError as e:
                failed(f"{path}:{n+e.lineno-1}: column {e.colno} has invalid JSON. {e.msg}. Use a JSON object.")
            except RecursionError:
                failed(f"{at}: too deeply nested. Use a smaller object.")
            except BrokenList as e:
                failed(f"{at}: {e}", row)
            except ValueError as e:
                failed(f"{at}: {e}", row, broken=False)
            if name == "forms": self.bad_forms.append(self.faults[-1])
            if name == "standards":
                # Report a line without a place, but never treat a missing machine as "*".
                if not isinstance(row, dict) or not row.get("runtime") or not row.get("machine"):
                    row = {}
                self.bad_standards.append((self._folders.index(path.parent), row, self.faults[-1]))
        self.notes.extend(unknown.values())

    def _problem(self, name, row, at, patterns):
        if name == "nights":
            if "file" in row["when"] and row.get("trial"):
                return f"{at}: a file with its own turn cannot be a trial."
            rule = {k: row[k] for k in ("when", "set") if k in row}
            runtimes = self._optional | self.get("runtimes", {})
            if why := engines.default_error(dict(defaults=[rule]), runtimes, night=True):
                return f"{at}: {why}"
            builds = {b for e in runtimes.values() for p in e.get("programs", {}).values() for b in (p.get("build"), *p.get("builds", {}))}
            for build in engines.choices(row["when"].get("build", [])) + [row.get("set", {}).get("build")]:
                if build and build not in builds:
                    genai = self.get("runtimes", {}).get("onnxruntime-genai", {})
                    driver = engines.android_driver(genai.get("programs", {}).get("android-arm64", {}))
                    if not (driver and engines.matches(row["when"], dict(runtime=driver.ENGINE)) and re.fullmatch("ort" + driver.FINAL, build)):
                        return f"{at}: unknown build {build!r}."
            for bits in engines.choices(row["when"]["bits"]):
                if not re.fullmatch(r"[1-9][0-9]*", bits): return f"{at}: unknown bits {bits!r}."
        if name == "packages":
            if row.get("state") == "android" or row["runtime"] == "onnxruntime-genai-android":
                if __package__:
                    from .programs import ortgenai_android
                else:
                    from programs import ortgenai_android
                if not ortgenai_android.valid(row):
                    return f"{at}: Invalid Android package set for {row['runtime']} {row['release']}."
                return
            entry = self.get("runtimes", {}).get(row["runtime"], {})
            names = package_names(entry)
            built = [s["built_from"] for s in entry.get("programs", {}).values() if "built_from" in s]
            pinned = any(b.get("pinned") for b in built)
            if names and built:
                if not swift_line(row, names, pinned): return f"{at}: Invalid Swift package set for {row['release']}."
            elif "state" in row or not names or set(names) != row["packages"].keys() or row["packages"][names[0]] != release_text(row["release"]):
                return f"{at}: Give the listed packages of {row['runtime']} with the engine at {row['release']}."
            return
        for target, key in _references(name, row):
            if name == "nights" and target == "runtimes" and key in self._optional: continue
            if name == "forms" and target == "machines" and key.startswith("kind:") and any(m.get("kind") == key[5:] for m in self.get(target, {}).values()):
                continue
            ref = self.get(target, {}).get(key)
            if ref is None:
                msg = f"{at}: unknown {target[:-1]} {key!r}. Add it to {target}.jsonl."
                if name == "columns":
                    self.broken.append(msg)     # nobody can say what stands in it
                if target != "facts" or name == "columns":
                    return msg
                self.notes.append(msg)
            elif name == "columns" and not ref["apart"]:
                return f'{at}: {key!r} has "apart":false. Remove it from "when".'
        if name == "notes": return
        if name == "forms" and (error := fields.form_error(row, self._marks, self.get("runtimes", {}))):
            return f"{at}: {error}"
        if name == "columns":
            pattern = _signature(row["when"])
            if pattern in patterns:
                return f'{at}: same "when" as {patterns[pattern]}. Change "when".'
            patterns[pattern] = at
        elif name != "forms" and (mark := row.get("mark")):
            # One file may stand twice, alone and with a companion such as a draft. The mark leads to the first.
            use = json.dumps([row.get("with"), row.get("facts")], sort_keys=True)
            other = self._uses.setdefault((mark, use), at)
            first = self._marks.get(mark) or row
            # Personal ids can name the same weights twice. A name alone cannot identify a copy.
            if first["model"] != row["model"]:
                other = self._locations["files", first["id"]]
            elif other != at and (mark.startswith("sha256:") or first["from"] == row["from"]):
                if {Path(place.rpartition(":")[0]).resolve() for place in (other, at)} == {(_mine() / "files.jsonl").resolve()}:
                    other = at
            if other != at:
                msg = f'{at}: duplicate mark {mark!r}. Add other names to "also" on the first entry.'
                if other.rpartition(":")[0] == at.rpartition(":")[0]:
                    self.broken.append(msg)     # nobody can say which of the two holds
                return msg
            self._marks.setdefault(mark, row)

    def _wrong_places(self, places):
        """What the places of a line name that is not there, or None."""
        known = {"machine": ["*", *self.get("machines", {}), *(f"kind:{kind}" for kind in MACHINES)],
                 "processor": ["*", *self.get("processors", {})], "runtime": self.get("runtimes", {})}
        for place in places if isinstance(places, list) else [None]:
            if not isinstance(place, dict) or not place:
                return 'needs a list such as [{"machine": "kind:Mac", "processor": "gpu"}]'
            for field, name in place.items():
                if field not in known:
                    return f"has no field {field!r}, only machine, processor and runtime"
                names = engines.choices(name) if field == "runtime" else [name]
                if not names:
                    return "needs at least one runtime"
                for key in names:
                    if field == "runtime" and not isinstance(key, str):
                        return f"needs the ids of runtimes, not {key!r}"
                    if not isinstance(key, str) or key not in known[field]:
                        return f"names no {field}: {key!r}"

    def _keep_good(self, name, patterns):
        """The last line of each key that is right. Where a replacement is not, the line before it."""
        rows = self[name]
        for key, stack in list(rows.items()):
            while stack:
                at, row = stack.pop()
                if name in ("machines", "runtimes") and (why := engines.default_error(row, self.get("runtimes", {}) if name == "machines" else None)):
                    self.faults.append(f"{at}: {why}")
                    continue
                if name in ("nights", "columns", "files", "tasks", "forms", "cautions", "bounds", "asides", "withheld", "packages", "notes") and (error := self._problem(name, row, at, patterns)):
                    self.faults.append(error)
                    if name == "packages": self.bad_packages[error] = key[0]
                    if name == "forms": self.bad_forms.append(error)
                    continue
                rows[key], self._locations[name, key] = row, at
                for old, _ in stack:
                    self.notes.append(f"{at}: replaces {key!r} from {old}.")
                break
            else:
                del rows[key]

    def _validate(self):
        patterns = {}
        self._validate_lines(patterns)
        for key, at in self._private.items():
            if at and self.get("machines", {}).get(key, {}).get("public") is not False:
                # Without this line the machine would look like one that may be shown.
                self.broken.append(f"{at}: this line of a private machine cannot be used. Correct it.")

    def _validate_lines(self, patterns):
        for name in sorted(self, key=lambda name: name in ("columns", "files", "cautions", "bounds", "asides", "machines", "packages")):        # what a line names is there before it
            if name not in ("forms", "nights", "withheld", "notes"):
                self._keep_good(name, patterns)
        runtimes = self.get("runtimes", {})
        for key, entry in list(runtimes.items()):
            if "runtime" not in entry: continue
            name = entry["runtime"]
            parent = runtimes.get(name) if isinstance(name, str) else None
            if not parent or "runtime" in parent or key not in parent.get("counted_apart", ()):
                if key not in self._optional:
                    self.faults.append(f'{self._locations["runtimes", key]}: runtime must name an entry with {key!r} in "counted_apart", received {name!r}.')
                del runtimes[key]
        if "nights" in self: self._keep_good("nights", patterns)
        if "withheld" in self: self._keep_good("withheld", patterns)
        if "notes" in self: self._keep_good("notes", patterns)
        columns = self.get("columns", {})
        for nested in (False, True):        # a line whose own "under" was wrong can still have others under it
            for key, row in list(columns.items()):
                name = row.get("under", key)
                over = columns.get(name) if isinstance(name, str) else None
                if "under" not in row:
                    continue
                when = row["when"]
                if over is None:
                    why = f"names no column: {name!r}"
                elif nested and "under" in over:
                    why = f"names {name!r}, which stands under another column itself"
                elif len(when) != len(over["when"]) + 1 or any(when.get(k) != v for k, v in over["when"].items()):
                    why = f"names {name!r}, which is not this column with the usual value of one fact"
                else:
                    continue
                self.faults.append(f'{self._locations["columns", key]}: under {why}. The line stands without it.')
                columns[key] = {k: v for k, v in row.items() if k != "under"}
        machines = self.get("machines", {})
        for key, row in machines.items():
            if "behind" not in row:
                continue
            name, at, way = row["behind"], self._locations["machines", key], [key]
            while isinstance(name, str) and name in machines and name not in way:
                way.append(name)
                name = machines[name].get("behind")
            if not (isinstance(row["behind"], str) and row["behind"]):
                why = "needs the id of another machine"
            elif row["behind"] == key:
                why = "names the machine itself"
            elif name == key:
                why = f"names {row['behind']!r}, which stands behind this machine itself"
            else:
                if row["behind"] not in machines:
                    self.notes.append(f"{at}: behind names {row['behind']!r}, and no list has this machine.")
                continue
            self.faults.append(f"{at}: behind {why}. The line stands without it.")
            del row["behind"]
        for row in self.get("models", {}).values():
            for name in (row.get("base"), *row.get("also", [])):
                self._repositories.setdefault(name, set()).add(row["id"])
            say = row.get("thinking", {}).get("say")
            for name in say if isinstance(say, dict) and "runtimes" in self else ():
                if name not in self["runtimes"]:
                    self.notes.append(f'{self._locations["models", row["id"]]}: thinking tells {name!r} something, and no list has this runtime.')
        for row in self.get("files", {}).values():
            if row["from"].startswith("hf:"):
                parts = row["from"][3:].rstrip("/").split("/")
                for n in range(2, len(parts) + 1):
                    self._repositories.setdefault("/".join(parts[:n]), set()).add(row["model"])
        if "releases" in self:
            self["releases"] = Releases(self["releases"])
        kinds = {k for r in self.get("runtimes", {}).values() for k in r["kinds"]}
        for row in self.get("files", {}).values():
            at = self._locations["files", row["id"]]
            if row["kind"] not in kinds:
                self.notes.append(f'{at}: no runtime reads {row["kind"]!r}. Add one to runtimes.jsonl.')
            for field in ("first_on", "beside_on", "made_for"):
                if field in row and (why := self._wrong_places(row[field])):
                    unknown = why.startswith("names no runtime")
                    self.faults.append(f"{at}: {field} {why}. " + ("Nothing runs under that id." if unknown else "The line stands without it."))
                    if not unknown: del row[field]
            for mark in row.get("also", []):
                other = self._marks.setdefault(mark, row)
                if other and other is not row:
                    self.notes.append(f"{at}: ambiguous alias {mark!r}. Use a unique mark.")
                    if other.get("mark") != mark:
                        self._marks[mark] = None
        if "forms" in self:
            self._keep_good("forms", patterns)       # by now every mark of every file leads to it

def read(*folders, broken="stop", _changes=None):
    """Overlay folders in order. Use broken="keep" for repairs."""
    folders = tuple(map(Path, folders)) or tuple(layers())
    lists = Lists()
    lists._folders = folders
    for folder in folders:
        lists._local, lists._slots = {}, {}
        if not folder.is_dir():
            lists.notes.append(f"{folder} is missing. Create the folder to add lists.")
            continue
        edits = _changes if _changes and folder == folders[-1] else {}
        paths = set(folder.glob("*.jsonl")) | set(folder.glob("runtimes/*.json")) | edits.keys()
        for path in sorted(paths, key=lambda p: (p.suffix == ".json", p)):
            try:
                lists._load(path, edits[path] if path in edits else path.read_bytes())
            except OSError as e:
                lists.faults.append(f"{path}:1: {e.strerror}. Check file permissions.")
        for key, (path, n) in lists._slots.items():
            if ("runtimes", key) not in lists._local:
                lists.faults.append(f"{path}:{n}: missing runtimes/{key}.json. Write it or give the full entry here.")
    lists._validate()
    if lists.broken and broken != "keep":
        raise BrokenList("\n".join(lists.broken))
    return lists

def _counted_answers():
    root = _HERE.parent
    if not (root / "results/school-maths").is_dir():
        print("results/school-maths is missing. Only failed checks are retained.", file=sys.stderr)
        return None
    if str(root) not in sys.path: sys.path.append(str(root))
    try:
        from next import answers_list
        return answers_list.Published()
    except Exception as e:
        raise BrokenList(f"The verdicts on model files cannot be made from results/school-maths: {type(e).__name__}: {e}") from e


def answers(lists):
    """The user's own verdicts lie over both the shipped lines and newer counts."""
    rows, shipped = lists.get("answers", {}), _HERE / "lists"
    if shipped not in [Path(f).resolve() for f in getattr(lists, "_folders", ())]: return rows
    own = {k: v for k, v in rows.items() if shipped not in Path(lists.where("answers", k).rpartition(":")[0]).resolve().parents}
    if not hasattr(lists, "published_counts"):
        lists.published_counts = _counted_answers()
    if lists.published_counts is None: return {k: v for k, v in rows.items() if not v["ok"]} | own
    return lists.published_counts.overlay({k: v for k, v in rows.items() if k not in own}) | own


def aside_of(lists, text):
    """The line of `asides` for a word beside a number: the one with this very text, else the most exact one whose * stands for a part of it."""
    asides = lists.get("asides", {})
    if text in asides:
        return asides[text]
    def fits(key):
        head, star, tail = key.partition("*")
        return star and len(text) >= len(head) + len(tail) and text.startswith(head) and text.endswith(tail)
    return asides.get(max(filter(fits, asides), key=len, default=None))

def _in_an_id(name, value):
    """fact=value. Letters, digits and . _ - stand as they are and every other sign as in an address, so none is taken for one that parts an id."""
    def text(v):
        return re.sub(r"[^\w.-]", lambda m: "".join(f"%{byte:02X}" for byte in m[0].encode("utf-8", "surrogatepass")), v)
    if value is None or isinstance(value, str):
        return f"{text(name)}={text(value or '')}"
    return f"{text(name)}:={text(json.dumps(value, ensure_ascii=False))}"        # neither a text nor a number nor a truth value

def row_id(machine, processor, model, task, facts):
    """The address of a row: the same whatever the lists call its column.
    facts: those of the column, each with its value as `conditions` has it."""
    text = json.dumps([machine, processor, model, task, sorted(facts.items())], ensure_ascii=False, separators=(",", ":"))
    return "r" + hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:10]

def column_of(lists, conditions, runtime=None, machine=None):
    runtime = engines.runtime_of(lists, runtime)
    definitions, usuals = lists.get("facts", {}), lists.get("usuals", {})
    facts = {}
    for key, fact in definitions.items():
        usual = next((usuals[k] for k in ((key, runtime, machine), (key, runtime, "*"),
                                          (key, "*", machine), (key, "*", "*")) if k in usuals), fact)
        value = _value(conditions.get(key))
        value = None if value == "" else value
        wanted = usual.get("usual")
        choices = wanted if isinstance(wanted, list) else [wanted]
        # The word usual is the usual value of every fact, also where a line names values.
        if fact["apart"] and value != "usual" and ("usual" not in usual or value not in (None, *map(_value, choices))):
            facts[key] = value
    facts.update((k, _value(conditions[k])) for k in sorted(conditions.keys() - definitions.keys())
                 if conditions[k] not in (None, "", "usual"))

    columns = lists.get("columns", {})
    matches = [r for r in columns.values() if r["when"].keys() == facts.keys()
               and all(facts[k] is not None and (v == "*" or facts[k] == _value(v)) for k, v in r["when"].items())]
    if matches:
        row = min(matches, key=lambda r: list(r["when"].values()).count("*"))
        # "*" stands for each value by itself: another value is another line.
        told = [(k, facts[k]) for k, v in row["when"].items() if v == "*" and facts[k] != "true"]
        words = ", ".join(str(v) if len(told) == 1 else f'{definitions[k]["label"]} {v}' for k, v in told)
        return Column("|".join([row["id"], *(f"{k}={v}" for k, v in told)]), row["label"] + (f" ({words})" if words else ""), True, facts)

    words = []
    for key, value in facts.items():
        fact = definitions.get(key, {})
        template = fact.get("words")
        if isinstance(template, dict):
            template = template.get(str(value)) or template.get("*")
        template = template or "{label} {value}"
        words.append(f"{key} not told" if value is None else
                     template.replace("{label}", fact.get("label", key)).replace("{value}", str(value)))
    code = "+".join(_in_an_id(key, value) for key, value in facts.items())
    while code in columns:
        code += "."
    return Column(code, ", ".join(words), False, facts)

def _sort_value(value):
    if value is None:
        return (0,)
    number = Decimal(str(value), context=Context(traps=[]))
    return (1, number) if number.is_finite() else (2, str(value))

def columns_in_order(lists, columns):
    positions = {key: i for i, key in enumerate(lists.get("columns", {}))}
    ranks = {key: i for i, key in enumerate(lists.get("facts", {}))}
    def order(column):
        names = sorted((ranks.get(k, len(ranks)), k) for k in column.facts)
        values = tuple(_sort_value(column.facts[k]) for _, k in names)
        if column.listed:
            return (0, positions.get(column.id, positions.get(column.id.split("|")[0])), values, column.id)
        return (1, names, values, column.label, column.id)
    return sorted(columns, key=order)

def _list_name(folder, name):
    if not name or Path(name).name != name or "\\" in name:
        raise ValueError(f"{folder}:1: invalid list name. Use a file name without its folder.")

def key_of(name, row):
    """What tells the entries of a list apart: one field, or several together."""
    fields = _LISTS.get(name, _BY_ID)[0].split()
    if name == "standards":
        optional = ("processor", "program", "since")
        _fields(row, {k: str for k in optional if k in row})
        return tuple(row.get(k, "") for k in (*fields, *optional))
    if name == "short_names" and "program" in row:
        _fields(row, {"program": str})
        fields.append("program")
    return row.get(fields[0]) if len(fields) == 1 else tuple(row.get(f) for f in fields)

@contextmanager
def _locked(folder, name=None):
    if name is not None:
        _list_name(folder, name)
    # A folder lock covers references between files. The OS releases it on exit.
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lists.lock").open("a+", encoding="utf-8") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield (_HERE / "lists", folder) if folder.resolve() == _mine().resolve() else (folder,)

def _replace(path, data):
    tmp = NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(data)
        Path(tmp.name).replace(path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)

def append_packages(path, lines, runtimes, tell=print, still_wanted=None):
    """Keep earlier lines byte for byte, including ones written during lookup. still_wanted raises when nobody waits for these any more."""
    return _write_packages(path, lines, runtimes, tell, still_wanted)


def lock_packages(pair, tell, **lock):
    """Add the installer's first lock to the winning release decision."""
    book = read()
    key = pair["runtime"], pair["release"]
    pinned = dict(pair, **lock)
    path = layers()[1] / "packages.jsonl"
    winner = _write_packages(path, [pinned], book["runtimes"], tell)[key]
    book["packages"][key] = winner
    if not can_extend(pinned, winner): raise ValueError("The saved set differs. Try the build again.")


def _write_packages(path, lines, runtimes, tell, still_wanted=None):
    def show(line):
        if line.get("state") in ("waiting", "passed"): return line["release"] + " " + line["state"]
        versions = ", ".join(f"{p} {v}" for p, v in line["packages"].items())
        if line.get("state") == "android": return versions
        if "pip" in line: return versions + ", pip " + line["pip"]
        return versions + " at " + ", ".join(line["commits"].values())
    def checked(data):
        book = Lists()
        book._local, book._slots = {}, {}
        book._load(path, data, "packages")
        book["runtimes"] = runtimes
        book._keep_good("packages", {})
        # Leave unrelated invalid decisions in place, including their line numbers.
        writing = {line["runtime"] for line in lines}
        for fault in book.faults:
            if path.parent != _mine() or fault not in book.bad_packages or book.bad_packages[fault] in writing:
                raise BrokenList(fault)
        return book
    with _locked(path.parent):
        if still_wanted: still_wanted()
        data = path.read_bytes() if path.exists() else b""
        book = checked(data)
        saved = book["packages"]
        parts = data.splitlines(keepends=True)
        positions = {key:int(book.where("packages", key).rsplit(":", 1)[1])-1 for key in saved}
        for line in lines:
            key = line["runtime"], release_text(line["release"])
            old = saved.get(key)
            if old:
                if old == line: continue
                if not can_extend(old, line):
                    if line.get("state") != "waiting" and not can_extend(line, old):
                        tell(f"The sets differ. Keeping {show(old)} instead of {show(line)}")
                    continue
                if old.get("state") not in ("waiting", "android") and ("Package.resolved" in old or "Package.resolved" not in line):
                    continue
            else:
                if parts and not parts[-1].endswith(b"\n"): parts[-1] += b"\n"
                positions[key] = len(parts)
                parts.append(b"")
            saved[key] = line
            parts[positions[key]] = (json.dumps(line) + "\n").encode()
        result = b"".join(parts)
        if result != data:
            checked(result)
            _replace(path, result)
        return saved

def add_line(folder, name, entry):
    return add_lines(folder, [(name, entry)])[0]

def _first(lines, file):
    """The place, from 0, of the first line for the model and kind of this file. None: there is none."""
    for i, line in enumerate(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and all(row.get(k) == file.get(k) for k in ("model", "kind")):
            return i

def put_first(folder, key, dry=False):
    """Moves a file before the others of its model and kind in its list. False: it is the first already."""
    path = Path(folder) / "files.jsonl"
    with _locked(Path(folder)) as folders:
        n = int(read(*folders).where("files", key).rsplit(":", 1)[1]) - 1
        lines = path.read_bytes().splitlines(keepends=True)
        i = _first(lines, json.loads(lines[n]))
        if i == n:
            return False
        line = lines.pop(n)
        lines.insert(i, line if line.endswith(b"\n") else line + b"\n")
        data = b"".join(lines)
        read(*folders, _changes={path: data})
        if not dry:
            _replace(path, data)
    return f"{path}:{i + 1}"

def add_lines(folder, rows, first=False):
    """Several entries of any lists, all of them or none. Gives the place of each. first: a file stands before the others
    of its model and kind."""
    folder, changes, places = Path(folder), {}, []
    for name, _ in rows:
        _list_name(folder, name)
    with _locked(folder) as folders:
        def now(path):
            return changes[path] if path in changes else path.read_bytes() if path.exists() else b""
        for name, entry in rows:
            path = folder / (name + ".jsonl")
            data = now(path)
            at = f"{path}:{len(data.splitlines()) + 1}"
            try:
                line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                encoded = (line + "\n").encode("utf-8")
            except (ValueError, TypeError, RecursionError):
                raise ValueError(f"{at}: invalid entry. Supply a UTF-8 JSON object.") from None
            if name == "runtimes" and len(line) > 300:
                key = entry.get("id") if isinstance(entry, dict) else None
                if not isinstance(key, str) or not key or any(c in key for c in "/\\:"):
                    raise ValueError(f"{at}: invalid runtime id. Use a file name without a path.")
                path = folder / name / (key + ".json")
                if now(path):
                    raise ValueError(f"{path}:1: duplicate key {key!r}. Use a different id.")
                at, data = f"{path}:1", b""
            lines = data.splitlines(keepends=True)
            i = _first(lines, entry) if first and name == "files" else None
            if i is None:
                changes[path] = data + (b"\n" if data and not data.endswith((b"\r", b"\n")) else b"") + encoded
            else:
                changes[path], at = b"".join([*lines[:i], encoded, *lines[i:]]), f"{path}:{i + 1}"
            places.append(at)
        checked = read(*folders, broken="keep", _changes=changes)
        faults = checked.faults
        if faults and (new := set(faults) - set(read(*folders, broken="keep").faults)):
            raise ValueError(min(new))
        # Nobody else writes here until the last file is in its place or the first one is back.
        before = {path: path.read_bytes() if path.exists() else None for path in changes}
        try:
            for path, data in changes.items():
                path.parent.mkdir(exist_ok=True)
                _replace(path, data)
        except BaseException:
            for path, data in before.items():
                if data is None:
                    path.unlink(missing_ok=True)
                elif path.read_bytes() != data:
                    _replace(path, data)
            raise
    return places

def remove_line(folder, name, key):
    folder = Path(folder)
    with _locked(folder, name) as folders:
        lists = read(*folders, broken="keep")
        if (name, key) not in lists._local:
            raise ValueError(f"{folder / name}.jsonl:1: no entry {key!r}. Use a key from this file.")
        path, n, row = lists._local[name, key]
        at = f"{path}:{n}"
        if error := next((f for f in lists.faults if f.startswith(at + ":")), None):
            raise ValueError(error)
        for other, rows in lists.items():
            for k, entry in rows.items():
                if (name, key) in _references(other, entry):
                    source = lists.where(other, k)
                    raise ValueError(f"{at}: {key!r} is used by {k!r} at {source}. Change that entry first.")
        single = path.suffix == ".json"
        if not single or key in lists._slots:
            source, n = lists._slots[key] if single else (path, n)
            lines = source.read_bytes().splitlines(keepends=True)
            del lines[n-1]
            _replace(source, b"".join(lines))
        if single:
            path.unlink()
        return row

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check", "column"])
    parser.add_argument("args", nargs="*")
    args = parser.parse_args()
    try:
        lists = read(*args.args) if args.command == "check" else read()
    except BrokenList as e:
        raise SystemExit(str(e))
    if args.command == "check":
        print(*lists.faults, *lists.notes, sep="\n")
        raise SystemExit(bool(lists.faults))

    conditions = dict(pair.split("=", 1) for pair in args.args if "=" in pair)
    if "" in conditions or len(conditions) != len(args.args):
        parser.error("Invalid condition. Give each name once as name=value.")
    print(json.dumps(column_of(lists, conditions)._asdict(), ensure_ascii=False))
