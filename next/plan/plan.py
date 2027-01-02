"""Form 2. Only the written order and budgets govern measurement."""
import json
import math
import re
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

_ASKED = set("runtime release file file_mark model task prompt_mark tokens processor settings".split())

def _answer(fn):
    @wraps(fn)
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}
    return call

def _require(test, reason):
    if not test: raise ValueError(reason)

def _name(x):
    return isinstance(x, str) and bool(x.strip())

def _positive(x):
    return type(x) is int and x > 0

def _order(rows):
    return sorted(((x["at"], x, r) for r in rows for x in r["launches"]), key=lambda x: x[0])

def _identity(row):
    return json.dumps([row["asked"], sorted(set(row["wants"]["numbers"])), row["wants"]["answer"],
                       [x["passes"] for _, x, _ in _order([row])]], sort_keys=True, allow_nan=False)

def _turns(rows):
    return [_identity(r) for _, _, r in _order(rows)]

def _place(doc):
    return doc["machine"], {_identity(r) for r in doc["rows"] if r["id"] in doc["base"]}

def _made(doc):
    stamp = datetime.fromisoformat(doc["made"].replace("Z", "+00:00"))
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)

def _validate(doc):
    _require(doc["form"] == 2 and type(doc["form"]) is int, "expected form 2")
    _require(all(_name(doc[k]) for k in ("sitting", "why", "machine")), "invalid header")
    _made(doc)
    rows, base = doc["rows"], doc["base"]
    _require(isinstance(rows, list) and rows, "no rows")
    ids = {r["id"] for r in rows}
    _require(len(ids) == len(rows) and all(map(_name, ids)), "invalid or repeated row id")
    _require(isinstance(base, list) and set(base) <= ids and len(set(base)) == len(base), "invalid base")
    groups, launches, order = defaultdict(list), set(), []
    for r in rows:
        _require(_name(r["group"]), "invalid group")
        groups[r["group"]].append(r)
        wants, asked = r["wants"], r["asked"]
        _require(isinstance(wants["numbers"], list) and all(map(_name, wants["numbers"]))
                 and type(wants["answer"]) is bool, "invalid wants")
        _require(isinstance(r["launches"], list) and r["launches"], "no launches")
        for x in r["launches"]:
            _require(_name(x["id"]) and x["id"] not in launches, "invalid or repeated launch")
            launches.add(x["id"])
            _require(_positive(x["at"]) and _positive(x["passes"]), "invalid position or passes")
            order.append(x["at"])
        _require(isinstance(asked, dict) and _ASKED <= asked.keys(), "incomplete asked")
    _require(len({json.dumps(r["asked"], sort_keys=True) for r in rows}) == len(rows), "repeated asked")
    _require(sorted(order) == list(range(1, len(order)+1)), "order must be 1 through launch count")
    _require(all(len(groups[r["group"]]) == 1 for r in rows if r["id"] in base), "base must stand alone")
    json.dumps(doc, allow_nan=False)
    return groups, launches

def _read(folder):
    doc = json.loads((folder / "plan.json").read_bytes())
    return doc, *_validate(doc)

def for_machine(doc):
    """Once the rows are chosen, leave other machines' preferences in the lists."""
    lines = doc.get("lines")
    if not isinstance(lines, dict) or not isinstance(lines.get("files"), dict) or not lines["files"]: return doc
    system = doc.get("platform", "").split("-")[0]
    kind = lines.get("machine", {}).get("kind") or ("iPhone" if system == "ios" else system.capitalize())
    here = "*", doc["machine"], "kind:" + kind
    files = lines["files"].copy()
    for key, file in files.items():
        if not isinstance(file, dict): continue
        line = files[key] = file.copy()
        line.pop("first_on", None)
        places = [p for p in line.pop("made_for", None) or [] if isinstance(p, dict) and p.get("machine", "*") in here]
        if places: line["made_for"] = places
    return dict(doc, lines=dict(lines, files=files))

@_answer
def make(folder, plan):
    _validate(plan)
    plan = for_machine(plan)
    root = Path(folder)
    root.mkdir(parents=True, exist_ok=True)
    _require(not any(root.iterdir()), "sitting folder must be empty")
    (root / "events.jsonl").touch(exist_ok=False)
    whole = root / "plan.json.part"         # a kill leaves no half of a plan
    whole.write_text(json.dumps(plan) + "\n", encoding="utf-8")
    whole.rename(root / "plan.json")
    return plan

def _event(e, launches=None):
    what = e["what"]
    _require(_name(e["at"]), "missing event time")
    if what == "closed": return _require(_name(e["how"]), "invalid closure")
    if what == "time-limit": return _require(_name(e["why"]), "missing reason")
    _require(_name(e["launch"]) and (launches is None or e["launch"] in launches), "unknown launch")
    if what == "ended":
        _require(_name(e["how"]) and type(e["exit"]) is int and isinstance(e["records"], list)
                 and all(map(_name, e["records"])), "invalid end")
    elif what == "left-out":
        _require(_name(e["why"]) and _name(e["code"]) and type(e["never"]) is bool, "invalid omission")
    elif what == "prepared":
        _require(_name(e["how"]) and type(e["exit"]) is int and _name(e["began"]), "invalid preparation")
    elif what == "removed":
        _require(_name(e["digest"]) and re.fullmatch("[0-9a-f]{64}", e["digest"])
                 and type(e["bytes"]) is int and e["bytes"] >= 0, "invalid removal")
    else: _require(what == "began", "unknown event")

@_answer
def append(folder, event):
    root = Path(folder)
    _event(event, _read(root)[2])
    data = (json.dumps(event, allow_nan=False) + "\n").encode()
    with (root / "events.jsonl").open("a+b", buffering=0) as out:
        if out.seek(0, 2):
            out.seek(-1, 2)
            if out.read(1) != b"\n": data = b"\n" + data
        _require(out.write(data) == len(data), "short write")
    return event

def _objects(path, notes, check=lambda obj: None):
    try:
        data = path.read_bytes()
    except Exception as exc:
        notes.append(f"{path.name}: {exc}")
        return
    for i, line in enumerate(data.splitlines() if path.suffix == ".jsonl" else [data], 1):
        try:
            if path.name == "events.jsonl" and not line.strip(): continue
            obj = json.loads(line)
            _require(isinstance(obj, dict), "expected object")
            check(obj)
            yield obj
        except Exception as exc:
            notes.append(f"{path.name} line {i}: {exc}")

def _records(root, ends, sitting, notes):
    owners, records, ids = defaultdict(set), defaultdict(list), Counter()
    for lid, end in ends.items():
        for name in end["records"] if end["what"] == "ended" else []:
            try:
                path = (root / name).resolve()
                _require(root in path.parents and path.suffix in (".json", ".jsonl"), "invalid record path")
                owners[path].add(lid)
            except Exception as exc:
                notes.append(f"{name}: {exc}")
    for path, lids in owners.items():
        for rec in _objects(path, notes):
            lid, rid = rec.get("launch"), rec.get("id")
            if not isinstance(rec.get("passes"), list) or not all(map(_name, (rid, lid, rec.get("set")))):
                notes.append(f"{path.name}: expected a launch record")
                continue
            valid = type(rec.get("form")) is int and rec["form"] == 1
            if not valid: notes.append(f"{path.name}: expected form 1")
            passes = []
            for item in rec["passes"]:
                p = item if isinstance(item, dict) else {}
                key = f"{rid}#{p['n']}" if _positive(p.get("n")) else None
                if valid:
                    if key: ids[key] += 1
                    if p.get("counts") is False and _name(p.get("why")): notes.append(p["why"])
                passes.append((key, p))
            if rec.get("set") != sitting or lid not in lids:
                notes.append(f"{path.name}: wrong sitting or launch")
            else:
                records[lid].append((rec, passes))
    return records, ids

def _differences(rec, asked, doc):
    lines = doc.get("lines", {})
    entry = lines.get("runtimes", {}).get(asked["runtime"], {})
    by_file = "by_file" in entry or entry.get("id") == "executorch"    # a Qwen-only plan leaves out by_file
    # The plan names the entry. Two entries may write the same runtime in a record.
    if "runtime" in entry:
        if rec.get("program") != asked["runtime"]:
            yield f"the record says program {rec.get('program')}, the plan {asked['runtime']}"
        asked = dict(asked, runtime=entry["runtime"])
    elif entry.get("counted_apart") or by_file:
        if __package__ == "next.plan":
            from .. import engines
        else:
            import engines
        if by_file:
            engine = engines.for_row(lines, doc["platform"], asked)
            name = engines.program_name(engine, engine["programs"][doc["platform"]]["program"])
            programs = {name}
            if isinstance(rec.get("way"), dict) and rec["way"].get("program", name) != name:
                yield f"the record says way.program {rec['way']['program']}, the plan {name}"
            count = asked.get("replies", 1)
            if not _positive(rec.get("asked_replies")) or rec["asked_replies"] != count or len(rec["passes"]) != count:
                yield f"the plan asks for {count} replies"
        else:
            programs = {engines.counted_by(entry, spec) for spec in entry.get("programs", {}).values()}
        if programs and None not in programs and rec.get("program") not in programs:
            yield f"the record says program {rec.get('program')}, the plan names another program"
    own = ("program_mark",) if "program_mark" in asked else ()      # a program of one's own has no release
    for key in ("form", "runtime", "release", *own, "model", "task", "prompt_mark", "tokens", "file", "file_mark"):
        field = {"file": "id", "file_mark": "mark", "tokens": "asked_tokens"}.get(key, key)
        source = rec.get("file") if "file" in key else rec
        expected = 1 if key == "form" else asked[key]
        present = isinstance(source, dict) and field in source
        actual = source[field] if present else "missing"
        if not present or json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
            yield f"the record says {key} {actual}, the plan {expected}"

def valid_number(p, name):
    values = p.get("values")
    measure = values.get(name) if isinstance(values, dict) else None
    value = measure.get("v") if isinstance(measure, dict) else None
    return type(value) in (int, float) and 0 < value < math.inf

def _passes(records, row, limit, ids, doc, says):
    slots, reasons, wants, missed = {}, [], row["wants"], False
    for rec, passes in records:
        wrong = list(_differences(rec, row["asked"], doc))
        if rec.get("broken"): wrong.append(str(rec["broken"]))
        reasons.extend(wrong)
        position, own = 0, any("reply" in p for _, p in passes)     # a launch with several replies tells them pass by pass
        for key, p in passes:
            if p.get("counts") is not True:
                if p.get("wanted") is not False: reasons.append(str(p.get("why") or "invalid pass"))
                continue
            position += 1
            if wrong or position > limit: continue
            before = len(reasons)
            if position in slots: reasons.append("duplicate pass")
            if not key or ids[key] != 1: reasons.append("invalid or duplicate id")
            for name in wants["numbers"]:
                if not valid_number(p, name):
                    reasons.append("missing or invalid " + name)
            said = p.get("reply") if own else rec.get("reply")
            if wants["answer"] and not _name(said): reasons.append("missing answer")
            slots[position] = len(reasons) == before
            if slots[position] and wants["answer"] and says:
                if __package__ == "next.plan": from .. import replies
                else: import replies
                missed |= replies.off_topic(said,says)
    return sum(slots.values()), reasons, missed

def _score(folder, answers=False):
    root = Path(folder).resolve()
    doc, members, launches = _read(root)
    began, ends, notes, closed = set(), {}, [], None
    stop = space = None
    for e in _objects(root / "events.jsonl", notes, lambda e: _event(e, launches)):
        if e["what"] == "closed":
            if not closed:
                closed = e["how"]
                if _name(e.get("why")): stop = e["why"]
                if closed == "stopped" and e.get("space") is True: space = stop
        elif e["what"] == "time-limit":
            # The runner has exited, even if it could not close the sitting itself.
            closed, stop = closed or "stopped", e["why"]
        elif e["what"] == "began": began.add(e["launch"])
        elif e["what"] == "prepared":
            if "why" in e: began.discard(e["launch"])          # left out: the launch is still to come
        elif e["what"] in ("ended", "left-out"): ends.setdefault(e["launch"], e)
    readings = {lid: e["why"] for lid, e in ends.items() if e["what"] == "ended" and e["how"] != "cannot_load" and _name(e.get("why"))}
    notes.extend(readings.values())
    records, ids = _records(root, ends, doc["sitting"], notes)
    rows, groups, tried, never, chip, faults, unread = {}, {}, set(), {}, {}, set(), {}
    for row in doc["rows"]:
        task = doc.get("lines", {}).get("tasks", {}).get(row["asked"]["task"], {})
        says = answers and task.get("answer",True) and task.get("says")
        missed = False
        rid, asked, good, reasons, status = row["id"], 0, 0, [], "not-reached"
        for i, (_, x, _) in enumerate(_order([row]), 1):
            lid, limit = x["id"], x["passes"]
            asked += limit
            end = ends.get(lid, {})
            if lid in began: tried.add(rid)
            if "cannot_load" in (end.get("how"), end.get("code")) and _name(end.get("why")): unread[rid] = end["why"]
            if end.get("what") == "left-out":
                reasons.append(end["why"])
                if end["never"] and rid not in unread: (chip if end["code"] == "chip" else never)[rid] = end["why"]
                if status == "not-reached": status = "left-out"
            elif end or lid in began:
                status = "short"
                passed, issues, miss = _passes(records[lid], row, limit, ids, doc, says)
                missed |= miss
                good += passed
                if passed < limit and end and end["how"] != "crowded": faults.add(rid)
                reasons.extend(issues)
                if passed < limit and not issues:
                    how = end.get("how", stop or "no end")
                    reasons.append("missing passes" if how == "ok" else how)
            else: reasons.append(stop or f"launch {i} not reached")
        rows[rid] = dict(asked=asked, good=good, state="whole" if good == asked else status,
                         why="; ".join(dict.fromkeys(reasons)) or "all passes present")
        if missed: rows[rid]["missed"] = True
    base = next((rows[i]["why"] for i in doc["base"] if rows[i]["state"] != "whole"), None)
    never.update((r, why) for r, why in chip.items() if r in tried or r in doc["base"])
    asked = {r["id"]: r["asked"] for r in doc["rows"]}
    for r, why in unread.items():
        # Two releases that are held against each other need both.
        pair = any(r in ids and asked[r]["runtime"] == asked[x]["runtime"] and asked[r]["release"] != asked[x]["release"]
                   for ids in ([m["id"] for m in group] for group in members.values()) for x in ids)
        (never if pair or r in doc["base"] else chip)[r] = why
    for g, group in members.items():
        ids = [r["id"] for r in group]
        out = [r for r in ids if r in chip and r not in never]      # this machine's chip or this release cannot run it: no gap of its group
        if out == ids: never.update((r, chip[r]) for r in out); out = []
        why = next((rows[r]["why"] for r in ids if r not in out and rows[r]["state"] != "whole"), base)
        reading = next((readings[x["id"]] for r in group for x in r["launches"] if x["id"] in readings), None)
        groups[g] = dict(state="open" if why else "whole",
                         why=why or "; ".join(dict.fromkeys(chip[r] for r in out)) or reading or "all passes present")
        needed = [r for r in doc["rows"] if r["id"] in ids or r["id"] in doc["base"]]
        if why and not (faults - unread.keys()) & {r["id"] for r in needed} and any(
                ends.get(x["id"], {}).get("how") == "crowded" for r in needed for x in r["launches"]):
            groups[g]["crowded"] = True     # other programs alone stood in its way
    result = dict(rows=rows, groups=groups, base="open" if base else "whole", closed=closed, notes=notes)
    if space: result["space"] = space
    if unread: result["unread"] = unread
    return result, doc, members, tried, never

@_answer
def state(folder, answers=False):
    return _score(folder, answers)[0]

def _debt(wanted, folders, tries=2):
    targets, _ = _validate(wanted)
    _require(_positive(tries), "invalid try limit")
    history, unread, result = [], "", {}
    for path in sorted(set(map(Path, folders))):
        try:
            if (path / "plan.json").exists() or not path.is_dir():      # without a plan nothing was begun in it
                history.append(_score(path))
        except Exception as exc:        # it stops nothing: at worst something is measured once more
            unread += f"; {path.name} cannot be read ({exc})"
    history = sorted((h for h in history if _place(h[1]) == _place(wanted)), key=lambda h: _made(h[1]))
    for g, members in targets.items():
        if members[0]["id"] in wanted["base"]: continue
        turns, failed = _turns(members), set()
        done = busy = stop = None
        gap = "owed", None, "not measured yet"
        for score, doc, groups, began, never in history:
            if score.get("space"): continue
            sid = doc["sitting"]
            ours = {r["id"] for r in doc["rows"] if _identity(r) in turns}
            if ours and not score["closed"]: busy = "busy", sid, "sitting still open"
            for h, rows in groups.items():
                if _turns([r for r in rows if r["id"] in ours]) != turns: continue
                gap = "owed", sid, score["groups"][h]["why"]
                if score["groups"][h]["state"] == "whole":
                    done = "done", sid, gap[2] if gap[2] in score["notes"] else "whole comparison"
                elif score["closed"] and ours & began and not score["groups"][h].get("crowded"):     # that says nothing of the program
                    failed.add(sid)
                    if len(failed) >= tries: stop = "given-up", sid, gap[2]
            for rid, why in never.items():
                if rid in ours or rid in doc["base"]: stop = "given-up", sid, why
        status, by, why = done or busy or stop or gap
        result[g] = dict(state=status, by=by, why=why + unread, tries=len(failed))
    return result

owed = _answer(_debt)

@_answer
def again(wanted, folders, tries=2, cannot=()):
    debt, cannot = _debt(wanted, folders, tries), set(cannot)
    owing = {g for g in debt if debt[g]["state"] == "owed"}
    waiting = {r["group"] for r in wanted["rows"] if r["id"] in cannot}
    selected = set() if set(wanted["base"]) & cannot else owing - waiting
    if not selected: return {"why": "what is owed cannot start now" if owing else "nothing owed"}
    doc = json.loads(json.dumps(wanted))
    doc["rows"] = [r for r in doc["rows"] if r["group"] in selected or r["id"] in doc["base"]]
    for i, (_, launch, _) in enumerate(_order(doc["rows"]), 1):
        launch["at"] = i
    return dict(for_machine(doc), sitting=uuid.uuid4().hex, made=datetime.now(timezone.utc).isoformat())
