"""Follow published references and claimed destinations without replaying the choices."""
import csv
from contextlib import nullcontext
from pathlib import Path
import json
from functools import lru_cache
from math import isfinite
import re
from collections import Counter, defaultdict
from .records import index, claimed_launches, TEST_SYSTEM
from .identity import Files
from .readings import form_one, public_name, with_log
from next import read_lists
from .column import encode, read
from .evidence import AXES, positive, tie, release, present, printed, metadata, release_group

PRIVATE = re.compile(r"(?i)([/\\](?:home|users)[/\\]|serial[ _-]*(?:number|no|num|id)?\s*['\"]?[:=]|s/n:)")
PRIVATE_WORD = "A word in this record is not for publication."
CONTACT = re.compile(r"(?i)\b(?:ssh|scp|adb(?= -))\s|host(?:name)?=(?!127\.0\.0\.1|localhost|0\.0\.0\.0)|(?<=[\w-])\.(?:local|lan)\b(?!\.)|\b[\w-]{1,40}@[a-z][\w-]*\.[a-z]+")
TEST_BUILD = re.compile(r"\b[0-9][0-9][A-Z][0-9]{4}[a-z]\b")
RELEASE = re.compile(r"\b[0-9]{2}[A-Z][0-9]+\b")

def clean(errors):
    return list(dict.fromkeys("Private home folder or serial number in diagnostic (withheld)"
                if PRIVATE.search(e) else e.replace("\n","\\n") for e in errors))

def place(row,rt="*",mode="all",m="*",i="*"):
    return f"Row {row}, runtime {rt}, view {mode}, measure {m}, number {i}"

def reason_for(reasons,view,missing):
    default = reasons.get("*")
    reason = reasons.get(view,default if missing else None)
    if isinstance(reason,dict):
        base = default if isinstance(default,dict) else dict.fromkeys(missing,default)
        return {m:base[m] for m in sorted(missing) if m in base} | reasons.get(view,{})
    return reason


def day_for(row,v):
    day = row.get("day")
    return day.get(v) if isinstance(day,dict) else day


def valid_value(value, key, measure):
    number = value[key]
    if positive(number):
        return True
    # A speed estimate can reach or cross zero at its open lower end.
    return (key == "low" and value.get("how") == "estimate"
            and type(number) in (int,float) and isfinite(number)
            and (number == 0 or measure.get("better") == "high"))


def test_versions(path, names):
    # A missing line in the reader's index must not hide a launch from the check.
    versions = set()
    with path.open(encoding="utf-8", newline="") as stream:
        for line in csv.DictReader(stream, delimiter="\t"):
            if line["platform"] in ("ios", "mac", "ipados") and TEST_BUILD.fullmatch(line["os_build"]):
                device = line["device"]
                versions.add((device, line["os_version"]))
                if device in names:
                    versions.add((names[device], line["os_version"]))
    return versions


def legacy_kind(raw):
    device = raw.get("device")
    device = device if isinstance(device, dict) else {"modelIdentifier": device}
    machine = str(device.get("modelIdentifier") or raw.get("machine") or device.get("model")).strip()
    name = device.get("systemName")
    platform = str(name or raw.get("platform") or "").strip().lower()
    kind = next((k for k in ("iOS","Mac","Windows","Android","Linux") if platform.startswith(k.lower())), None)
    model = next((k for k in ("Mac","iPhone","iPad") if machine.startswith(k)), None)
    fallback = name or raw.get("kind") or raw.get("platform")
    kind = kind or ("iPhone" if model == "iPad" else model) or (fallback.strip() if isinstance(fallback,str) else None)
    c, m = (raw[k] if isinstance(raw.get(k),dict) else {} for k in ("conditions","metrics"))
    embedded = (c.get("launchPasses") or raw.get("passes") or m.get("passes")
                or raw.get("iterations") or c.get("warmupIteration"))
    return kind, bool(m and not embedded)


def originals(path):
    """Resolve the keys of a linked file even if the reader misclassified its records."""
    def record(d):
        return isinstance(d,dict) and (form_one(d) or {"runtime","task","metrics"} <= d.keys())

    def decode(raw):
        try:
            return json.loads(raw)
        except (ValueError,RecursionError):
            return None

    try:
        raw = path.read_bytes()
    except OSError:
        return
    lines = bool({".jsonl",".ndjson"} & set(path.suffixes))
    data = decode(raw)
    if isinstance(data,dict) and not record(data) and all(map(record,data.values())):
        numbered = any(map(PRIVATE.search,data))
        for i,(k,d) in enumerate(data.items(),1):
            if not PRIVATE.search(k):
                yield f"item:{i}" if numbered else k, d
        return
    if data is None and lines:
        rows = [(i,decode(line)) for i,line in enumerate(raw.splitlines(),1) if line.strip()]
    else:
        rows = list(enumerate(data if isinstance(data,list) else [data],1))
    # One missing or repeated id switches the whole file to line numbers.
    ids = [d["id"].strip() if isinstance(d,dict) and isinstance(d.get("id"),str) else "" for _,d in rows]
    unique = len(set(ids)) == len(rows) and all(ids) and not any(map(PRIVATE.search,ids))
    for (i,d),name in zip(rows,ids):
        if record(d):
            key = name if unique else f"line:{i}"
            yield key if lines or len(rows) > 1 else None, d


def named_before_omission(d):
    """Private IDs, program names and settings are rejected before sets can split."""
    def hidden(value):
        if isinstance(value,dict):
            return any(hidden(v) for v in value.values())
        text = public_name(value) or ""
        return text == "[private]" or PRIVATE.search(text) or CONTACT.search(text)
    return (not any(PRIVATE.search(str(d.get(k))) for k in ("id","kind"))
            and not any(hidden(d.get(k)) for k in ("release","program","system","task","settings")))


def recorded_systems(path, source=None, current=None, errors=None):
    systems = {}
    for key, raw in originals(path):
        with errors.record((source,key)) if errors is not None else nullcontext():
            if current is not None:
                current[source, key] = with_log(path, raw)
            device, way = raw.get("device"), raw.get("way")
            machine = raw.get("machine")
            system = raw.get("system")
            if not form_one(raw):
                device = device if isinstance(device, dict) else {"modelIdentifier": device}
                machine = device.get("modelIdentifier") or machine or device.get("model")
                version = device.get("systemVersion") or device.get("osVersion")
                system = " ".join(s for s in (device.get("systemName"), version, device.get("systemBuild"))
                                  if isinstance(s, str)).strip() or raw.get("os")
            observed = way.get("system") if isinstance(way, dict) else None
            systems[key] = tuple(s.strip() if isinstance(s, str) else "" for s in (system, observed, machine))
    return systems


def launches_on_test_systems(xs, sessions, machines, current=None, errors=None, private=()):
    names = {alias:key for key,line in machines.items() for alias in line.get("also", ())}
    systems_file = read_lists.system_file()
    versions = None

    @lru_cache(None)
    def builds(path):
        text = path.read_text(encoding="utf-8", errors="replace")
        codes, reported = [], []
        for build, value in re.findall(
                r"(?i)\b(?:(BuildVersion|OS\s*Build\s*Update)|ProductVersion|OS\s*Version(?:\s*Number)?)\s*[:=]\s*([\w.]+)", text):
            (codes if build else reported).append(value)
        if len(set(reported)) <= 1:
            return {reported[0] if reported else None: codes}
        by_version = defaultdict(list)
        if len(reported) == len(codes):
            for version, code in zip(reported, codes):
                by_version[version].append(code)
        return by_version

    @lru_cache(None)
    def evidence(source):
        # A set under the first root can have the same name as a second root.
        for prefix, root in sessions.items():
            name = Path(source.removeprefix(prefix))
            if not source.startswith(prefix) or name.is_absolute() or ".." in name.parts or not (root / name).is_file():
                continue
            systems = recorded_systems(root / name, source, current.setdefault(prefix, {}) if current is not None else None, errors)
            for folder in name.parents:
                if not folder.parts and len(name.parts) > 1 and not re.fullmatch(
                        r"device-jsonl(?:-flagged)?|app-path.*|beside", name.parts[0]):
                    break
                path = root / folder / "session_provenance.txt"
                if path.is_file():
                    return systems, builds(path)
            return systems, {}
        return {}, {}

    # A private file name can remove the only launch of a set after it was named.
    if sessions:
        for key in private:
            with errors.record(key):
                evidence(key[0])

    def fields(x, system, observed):
        if not sessions:
            yield system, observed, "", {}
            return
        # A release in one record cannot vouch for another record in the same file.
        refs = x.get("records") or [dict(source=p, record=x.get("record")) for p in x["source"]]
        fallback = system.partition(" (")[0], observed.partition(" (")[0], ""
        for ref in refs:
            key = ref["source"], ref["record"]
            with errors.record(key) if errors is not None else nullcontext():
                systems, notes = evidence(ref["source"])
                yield (*systems.get(ref["record"], fallback), notes)

    for x in xs:
        machine = x.get("machine") or ""
        system = (x.get("system") or "").strip()
        observed = ((x.get("way") or {}).get("system") or "").strip()
        if TEST_BUILD.search(system) or TEST_BUILD.search(observed):
            yield x
            continue
        for primary, other, device, notes in fields(x, system, observed):
            if TEST_BUILD.search(primary) or TEST_BUILD.search(other):
                yield x
                break
            if RELEASE.search(primary):
                continue
            version = next((s.split()[-1] for s in (primary,other)
                            if re.fullmatch(r"(?:(?:iOS|macOS|iPadOS)\s+)?(?:Version\s+)?[0-9.]+", s)), None)
            codes = notes.get(version, notes.get(None))
            if codes and (version or x.get("kind") in ("Mac","iPhone","iPad")
                          or machine.startswith(("Mac","iPhone","iPad"))
                          or not primary or primary.startswith(("macOS","iOS","iPadOS"))):
                if any(TEST_BUILD.fullmatch(c) for c in codes):
                    yield x
                    break
                if any(RELEASE.fullmatch(c) for c in codes):
                    continue
            if version and not RELEASE.search(other):
                if versions is None:
                    versions = test_versions(systems_file, names)
                device = device or machine
                if (device, version) in versions or (names.get(device), version) in versions:
                    yield x
                    break


def copies_of_another_machine(inputs, roots):
    """Yield the inputs that were put aside as copies although the two files name different machines or units.

    Each machine names its first set of a day by the date alone. An id can therefore stand in the records of two machines."""
    @lru_cache(None)
    def measured_on(source):
        for prefix, root in (roots or {}).items():
            name = Path(source.removeprefix(prefix))
            if (not source.startswith(prefix) or name.suffix != ".json" or name.is_absolute() or ".." in name.parts
                    or not (root / name).is_file()):
                continue
            try:
                record = json.loads((root / name).read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                return None
            return (record["machine"], record.get("unit")) if isinstance(record, dict) and record.get("machine") else None
        return None

    for entry in inputs:
        if isinstance(entry, dict) and entry.get("went") == "duplicate" and isinstance(entry.get("source"), str):
            origin = str(entry.get("why")).removeprefix("Duplicate of ").removesuffix("; left out by a check")
            one, other = measured_on(entry["source"]), measured_on(origin)
            if one and other and one != other:
                yield entry, origin, one[0], other[0]


def check_sources(xs, lists, errors, sessions, current=None, private=()):
    for x in launches_on_test_systems(xs, sessions, lists.get("machines", {}), current, errors if current is not None else None, private):
        if current is not None:
            errors.locate(launch=x["id"])
        errors.append(f"Launch {x['id']} should have been left out. {TEST_SYSTEM}")
    if current is not None:
        errors.locate()


def inspect(xs,lists,view,pairs,inputs,errors,sources=None,exclusions=(),row_of=None,omitted=None,affected=(),sessions=None):
    removed = (omitted or {}).get("numbers", ())
    absent = (omitted or {}).get("rows", ())
    numbers, seen, claims = view["numbers"], Counter(), defaultdict(list)
    for name,doc in (("view",view),("pairs",pairs),("inputs",inputs)):
        if not isinstance(doc,dict if name=="view" else list):
            raise ValueError(f"{name} has incorrect type {type(doc).__name__}")
        try:
            text = json.dumps(doc,allow_nan=False,ensure_ascii=False)
        except ValueError:
            errors.append(f"{name} expected only finite JSON numbers")
            text = str(doc)
        if PRIVATE.search(text):
            errors.append(f"{name} expected public fields, found home folder or serial number")
    catalogs = {name:{line["id"] for line in view[name] if isinstance(line.get("id"),str)}
                for name in [*(k+"s" for k in AXES),"measures","views"]}
    for name,ids in catalogs.items():
        if len(ids) != len(view[name]):
            errors.append(f"Page {name} needs one entry per text id")
    if set(numbers) | set(map(str,removed)) != {str(i+1) for i in range(len(numbers)+len(removed))}:
        errors.append("Number ids must run from 1 without gaps")
    listed = {c["id"] for c in view["conditions"] if c.get("listed") is True}
    display = defaultdict(set)
    days = {v["id"] for v in view["views"] if v.get("one_day")}
    if sources is None:
        sources = index(xs,inputs=inputs)
    for entry, origin, one, other in copies_of_another_machine(inputs, sessions):
        errors.append(f"Input {entry['source']} counts as a copy of {origin}, but the first was measured on {one} and the second on "
                      + (other if one != other else "another unit of it"))
    files = Files(lists,xs)
    destinations = defaultdict(set)
    covered = defaultdict(set)

    originals = defaultdict(list)
    for entry in inputs:
        if entry.get("went") != "duplicate":
            key = entry.get("source"),entry.get("record")
            originals[key[0]].append((entry.get("to"),key in affected))
    for entry in inputs:
        p,to = entry.get("source"),entry.get("to")
        key = (p,entry.get("record"))
        seen[key] += 1
        if not isinstance(p,str) or not p.strip() or "record" not in entry or "why" not in entry:
            errors.append(f"Input {p} needs source, record and why, found {entry}")
        sentence = isinstance(entry.get("why"),str) and entry["why"].strip()
        by_check = entry.get("why") == "left out by a check"
        if by_check and key not in affected:
            errors.append(f"Record {key} claims a number left out by a check but none of its numbers is out")
        other_kind = (entry.get("went") == "left-out" and
                      (key in exclusions or entry.get("why") in (TEST_SYSTEM, "Another kind of measurement", PRIVATE_WORD)))
        if key not in sources and (other_kind or entry.get("went") in ("duplicate","unreadable")):
            # A duplicate names the record that it repeats, and may name its numbers.
            copy = entry.get("went") == "duplicate"
            origin = entry["why"].removeprefix("Duplicate of ") if sentence else ""
            marked = origin.endswith("; left out by a check")
            if marked:
                origin = origin.removesuffix("; left out by a check")
            if not sentence or not ((to,marked) in originals.get(origin,()) if copy else to == []):
                errors.append(f"Input {p} has no launch, expected reasoned exclusion or the numbers of the record that it repeats, got {entry}")
            continue
        if key not in sources:
            errors.append(f"Input {p} names wrong launch {entry.get('record')}, expected reasoned exclusion")
            continue
        group = sources[key]
        if (entry.get("went") == "number" and isinstance(to,list) and 0<len(to)<=len(group)
                and all(type(i) is int for i in to) and len(set(to))==len(to)):
            resolved = claimed_launches(numbers,to,group)
            for i,x in resolved:
                covered[p].add(x["id"])
                claims[i].append(metadata(x,lists))
                destinations[x["id"]].add(i)
            if ({i for i,_ in resolved} != set(to) or any(str(i) not in numbers for i in to)
                    or entry.get("why") not in ("",None) and not by_check):
                errors.append(f"Record {p} needs existing numbers without exclusion, got {entry}")
        elif entry.get("went") != "left-out" or to != [] or not sentence:
            errors.append(f"Record {p} needs exactly one destination per contributing launch or a reason, got {entry}")
    for p in sorted(sources.loose.keys() - {p for p,_ in seen}):
        errors.append(f"Record path {p} expected once in inputs, got 0")
    listed_lids = {lid for n in numbers.values() for lid in n.get("launches",[])}
    for p,group in sources.loose.items():
        for x in group:
            if x["id"] not in covered[p] and not x.get("broken") and x["id"] in listed_lids:
                errors.append(f"Record {p} expected once in inputs for launch {x['id']}")
    for lid,ids in destinations.items():
        if len(ids)>1:
            errors.append(f"Launch {lid} has {len(ids)} destinations {sorted(ids)}, expected one")
    for path in sorted(sources.keys() | seen.keys(),key=repr):
        if seen[path] != 1:
            errors.append(f"Record {path} expected once in inputs, got {seen[path]}")
    keys, occurrences, shown, green, rows = {}, Counter(), {}, set(), set()
    for key,n in numbers.items():
        i = int(key)
        homes = {row_of(x) for x in claims[i]} if row_of else set()
        home = homes.pop() if len(homes) == 1 else None
        loc = place(home or (tuple(claims[i][0].get(k) for k in AXES[:4]) if claims[i] else "?"),n.get("runtime"),i=i)
        if row_of:
            errors.locate(number=i, row=home, runtimes=[n["runtime"]] if n.get("runtime") else [])
        if TEST_BUILD.search(n.get("system") or ""):
            errors.append(f"Number {i} should have been left out. {TEST_SYSTEM}")
        if not isinstance(key,str) or str(i) != key or i<1 or not claims[i]:
            errors.append(f"Number {key} needs a decimal text id and a launch group, got {len(claims[i])} sources")
        if claims[i]:
            # Several records may name the same number. Count a launch's
            # sources from its evidence, independently of repeated claims.
            claims[i] = list({a["id"]:a for a in claims[i]}.values())
            x = claims[i][0]
            keys[i] = release_group(lists,x), release(x), tie(x,claims[i])
            marks = {a["program_mark"] for a in claims[i] if a.get("program_mark")}
            if len(marks)>1:
                errors.append(f"{loc} mixes different program marks {sorted(marks)}, expected at most one")
            for a in claims[i][1:]:
                changed = [k for k in (*AXES[:-2],"runtime","program","release","unit","system","settings","conditions",
                           "draft","context","set","apart") if encode(a.get(k)) != encode(x.get(k))]
                if changed or files.group(a["file"]) != files.group(x["file"]):
                    errors.append(f"{loc} mixes different {changed or 'files'} in launches {x['id']} and {a['id']}")
            ids = sorted({a["id"] for a in claims[i]})
            record_count = sum(len(a.get("records") or a["source"]) for a in claims[i])
            if type(n.get("records")) is not int or n.get("records") != record_count:
                errors.append(f"{loc} shows records {n.get('records')}, expected {record_count} input records")
            if type(n.get("runs")) is not int or n.get("runs") != len(ids):
                errors.append(f"{loc} shows runs {n.get('runs')}, expected {len(ids)} distinct launches")
            if "launches" in n and (not isinstance(n["launches"],list) or sorted(n["launches"]) != ids):
                errors.append(f"{loc} has wrong launches {n['launches']}, expected {ids}")
        if not isinstance(n.get("values"),dict):
            errors.append(f"{loc} expected values object, got {n.get('values')}")
            continue
        for k,value in n.items():
            if k in ("details","sources","program_mark") or (not present(value) and k != "order"):
                errors.append(f"{loc} must omit {k}")
        for m,v in n["values"].items():
            required = ("low","v","high")
            numeric = [k for k in ("low","v","high") if k in v and not
                       (k != "v" and v[k] is None and v.get("how") == "estimate")]
            where = loc.replace("measure *", "measure "+m)
            if (v.get("how","timed") not in ("timed","outside","estimate")
                    or m not in catalogs["measures"] or not set(required).issubset(v)
                    or not all(valid_value(v,k,lists.get("measures",{}).get(m,{})) for k in numeric)):
                errors.append(f"{where} expected listed measure with valid finite values, got {v}")
            elif any(printed(v[k]) != v[k] for k in numeric):
                errors.append(f"{where} exceeds seven significant digits, got {v}")
            elif ((m not in ("memory_mb", "memory_steady_mb") and v.get("how") != "estimate"
                   and not v["low"] <= v["v"] <= v["high"])
                  or None not in (v["low"],v["high"]) and v["low"]>v["high"]):
                # An estimate has the value that a table prints. It is made with another first step than the ends and can lie a little outside them.
                errors.append(f"{where} value {v['v']} outside bounds {v}")
            if "order" in v:
                clock = v["order"]
                if (v.get("how") == "estimate" or not isinstance(clock,dict) or set(clock) != set(required)
                        or not all(positive(x) and printed(x) == x for x in clock.values())
                        or not clock["low"] <= clock["v"] <= clock["high"]):
                    errors.append(f"{where} invalid order values {clock}")
    if row_of:
        errors.locate()
    owners, members = {}, {}
    for row in view["rows"]:
        rid = row.get("id")
        if not isinstance(rid,str) or not rid or rid in rows:
            errors.append(f"{place(rid)} expected a unique text id, got {rid!r}")
        rows.add(rid)
        for k in AXES[:-1]:
            if row.get(k) not in catalogs[k+"s"]:
                errors.append(f"{place(rid)} expected catalogued {k}, got {row.get(k)}")
        for rt,c in row["cells"].items():
            ids = c.get("all")
            loc = place(rid,rt)
            if rt not in catalogs["runtimes"] or not isinstance(ids,list) or any(type(i)!=int for i in ids):
                errors.append(f"{loc} expected known runtime with integer ids, got {ids}")
                continue
            members[rid,rt] = set(ids)
            occurrences.update(ids)
            owners.update(dict.fromkeys(ids,(rid,rt)))
            here = set(ids)
            for i in ids:
                owner = numbers.get(str(i),{}).get("runtime")
                if owner != rt:
                    errors.append(f"{loc} includes number {i} of different runtime {owner}, expected {rt}")
            for a,z in zip(ids,ids[1:]):
                if a not in keys or z not in keys:
                    continue
                group_a, release_a, tie_a = keys[a]
                group_z, release_z, tie_z = keys[z]
                if (group_a, release_z, tie_a) > (group_z, release_a, tie_z):
                    errors.append(f"{loc} puts {z} after older {a}, expected newer first")
            for k in ("show","why","beside","best"):
                for v in c.get(k,{}):
                    if v not in catalogs["views"] and (k,v)!=("why","*"):
                        errors.append(f"{loc} expected known view in {k}, got {v}")
            for v in sorted(catalogs["views"]):
                picks = c.get("show",{}).get(v,{})
                if (v,rid) in absent:
                    if picks:
                        errors.append(f"{place(rid,rt,v)} expected no picks after withholding, got {picks}")
                    continue
                why = c.get("why",{})
                if not isinstance(picks,dict):
                    errors.append(f"{place(rid,rt,v)} show has wrong form {picks}, expected object")
                    continue
                missing = catalogs["measures"]-picks.keys()
                reason = reason_for(why,v,missing)
                detailed = (isinstance(reason,dict) and reason.keys()==missing
                            and all(isinstance(s,str) and s.strip() for s in reason.values()))
                if missing and not detailed and not (isinstance(reason,str) and reason.strip()):
                    errors.append(f"{place(rid,rt,v)} lacks a sentence for {sorted(catalogs['measures']-picks.keys())}, got {reason}")
                for m,i in picks.items():
                    n = numbers.get(str(i),{})
                    if type(i)!=int or i not in here or m not in (n.get("values") or {}):
                        errors.append(f"{place(rid,rt,v,m,i)} expected a value from {ids}, got {i!r}")
                    elif v in days and n["day"] != day_for(row,v):
                        expected_day = day_for(row,v)
                        errors.append(f"{place(rid,rt,v,m,i)} different day {n['day']}, expected {expected_day}")
                    else:
                        shown[v,m,i] = (rid,rt)
                        display[i].add(v)
                for m in c.get("best",{}).get(v,[]):
                    k = (v,m,picks.get(m))
                    if m not in picks or row["condition"] not in listed or k in green:
                        errors.append(f"{place(rid,rt,*k)} cannot be best here, expected one mark on a listed choice")
                    green.add(k)
    for i in map(int,numbers):
        if occurrences[i]!=1:
            home = row_of(claims[i][0]) if row_of and claims[i] else None
            if row_of:
                errors.locate(**({"number":i} if not occurrences[i] else {}))
            errors.append(f"{place(home or '*',i=i)} occurs {occurrences[i]} times in all, expected once")
    if row_of:
        errors.locate()
    for change in view.get("changes",[]):
        rid,rt,m = (change.get(k) for k in ("row","runtime","measure"))
        ids = [change.get("from"),change.get("to")]
        if (not positive(change.get("percent")) or change.get("way") not in ("slower","faster")
                or any(type(i) is not int or i not in members.get((rid,rt),())
                       or m not in numbers.get(str(i),{}).get("values",{}) for i in ids)):
            errors.append(f"{place(rid,rt,'history',m,ids)} shows change {change}, expected two values "
                          "of the cell, slower or faster and a positive percent")
    comparable = set()
    rank = {line["id"]:i for i,line in enumerate(view["runtimes"])}
    for p in pairs:
        v,m,a,z = (p.get(k) for k in ("view","measure","a","b"))
        ra,rz = shown.get((v,m,a)),shown.get((v,m,z))
        if row_of:
            homes = [owners[i] for i in (a,z) if i in owners]
            errors.locate(views=[v], rows=sorted({r for r,t in homes}), row=p.get("row"),
                          runtimes=sorted({t for r,t in homes}))
        if p.get("strongest") is True:
            rz = owners.get(z)
            if (not ra or not rz or ra[0] != rz[0] or p.get("row") != ra[0] or ra[1] == rz[1]
                    or (v,m,z) in shown or m not in (numbers[str(z)].get("values") or {})
                    or type(a)!=int or type(z)!=int):
                errors.append(f"Expected a shown number and a hidden opponent in its row, got {p}")
        elif not ra or not rz or ra[0]!=p.get("row") or ra[1]==rz[1] or type(a)!=int or type(z)!=int:
            errors.append(f"Expected two displayed numbers from different runtimes in row of {a}, got {p}")
        elif rank[ra[1]] >= rank[rz[1]]:
            errors.append(f"Pair {v}, {m}, {a}, {z} is out of runtime order")
        if ra and rz and (p.get("row_b") != (rz[0] if ra[0]!=rz[0] else None)):
            errors.append(f"{place(ra[0],ra[1],v,m,a)} pair row_b {p.get('row_b')}, expected row of {z} across columns")
        # An estimate alone leaves a printed answer even with may false.
        told = isinstance(p.get("why"),str) and bool(p["why"].strip())
        best = p.get("for_best")
        order = p.get("order")
        compared = p.get("may") is True or (told and p["why"].split("; ",1)[0] == "an estimate that does not decide it")
        if order == "open":
            valid = told and (best in ("a","b","same") if compared else "for_best" not in p)
        else:
            valid = (p.get("may") and not told and order in ("a","b","same")
                     and best in (None,"a","b","same") and best != order)
        if "veto" in p:
            ids = p["veto"]
            if (not isinstance(ids,list) or not ids or not all(type(i) is int for i in ids)
                    or ids != [i for i in (z,a) if i in ids]):
                errors.append(f"Pair {v}, {m}, {a}, {z} has invalid veto {ids}")
        if type(p.get("may")) is not bool or not valid:
            errors.append(f"Pair {v}, {m}, {a}, {z} has inconsistent may, order, why or for_best")
        if compared and not p.get("strongest"):
            comparable.update(((v,m,a),(v,m,z)))
        loser = {"a":z,"b":a}.get(p.get("for_best") or p.get("order"))
        if compared and (v,m,loser) in green and (not p.get("strongest") or loser==a):
            rt = shown.get((v,m,loser),(None,"?"))[1]
            errors.append(f"{place(p.get('row'),rt,v,m,loser)} marked best but loses in {p}")
    if row_of:
        errors.locate()
    for v,m,i in sorted(green-comparable):
        rid,rt = shown.get((v,m,i),("?","?"))
        errors.append(f"{place(rid,rt,v,m,i)} marked best without a comparable pair")
    return display

def without_manifest(entries, errors):
    if any(e.get("why") in (TEST_SYSTEM, "Measured on a test version of the system.") for e in entries):
        errors.append("The count of records on test systems needs the list of records.")


def faults(launches,lists,view,pairs,inputs,options=None):
    errors = []
    try:
        lists = read(lists)
        check_sources(launches, lists, errors, (options or {}).get("session_roots"))
        inspect(launches,lists,view,pairs,inputs,errors,sessions=(options or {}).get("session_roots"))
        without_manifest(view.get("left_out", ()), errors)
    except (ValueError,TypeError,KeyError,AttributeError,IndexError,OverflowError) as e:
        errors.append(f"Expected valid table references, found {e}")
    return clean(errors)
