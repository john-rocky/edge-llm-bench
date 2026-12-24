"""The records of a sitting that lie in a folder of their own inside it, where build_summary.py reads no number from: runs with a flag, a round that
was cut short. ./bench page and the dashboard read them, to say that a run was made whose numbers do not count. Stdlib only."""
import collections
import json
import os


def records(raw, sitting):
    """[(arm, model id, task, version, folder, day)] of the records set aside in one folder of `raw`, in the order of their files."""
    out, base = [], os.path.join(raw, sitting)
    for place in sorted(os.listdir(base) if os.path.isdir(base) else ()):
        inside = os.path.join(base, place)
        if place.startswith("app-path") or place == "device-jsonl" or not os.path.isdir(inside):
            continue
        for name in sorted(n for n in os.listdir(inside) if n.endswith(".json")):
            try:
                with open(os.path.join(inside, name), encoding="utf-8") as fh:
                    record = json.load(fh)
            except (OSError, ValueError):
                continue
            if isinstance(record, dict) and isinstance(record.get("model"), dict):
                out.append((record.get("runtime"), record["model"].get("id"), record.get("task"), str(record.get("engineVersion") or ""), place,
                            str(record.get("timestamp") or "")[:10]))
    return out


def whole_rows(raws, rows):
    """{(device, arm, model id, task): [(day, version)]} of the rows of a sitting whose every record was set aside, so that no table can show that the
    sitting ran them. rows: device-runs.csv, which says the device of a sitting; a sitting without any row there says it in SESSION.json."""
    device, counted, out = {}, set(), collections.defaultdict(set)
    for r in rows:
        sitting = os.path.basename(r["campaign"])
        device.setdefault(sitting, r["device"])
        counted.add((sitting, r["runtime"], r["model_id"], r["task"]))
    for raw in raws:
        for sitting in sorted(os.listdir(raw) if os.path.isdir(raw) else ()):
            for arm, model_id, task, version, _, day in records(raw, sitting):
                if (sitting, arm, model_id, task) in counted:
                    continue
                if sitting not in device:
                    try:
                        with open(os.path.join(raw, sitting, "SESSION.json"), encoding="utf-8") as fh:
                            session = json.load(fh)
                    except (OSError, ValueError):
                        session = {}
                    device[sitting] = session.get("device_identifier") or session.get("device") or ""
                out[device[sitting], arm, model_id, task].add((day, version))
    return {place: sorted(found) for place, found in out.items()}
