"""Which phones' results are published here: one list for the files that git tracks and for automatic posts."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ("device", "deviceId", "deviceName", "modelIdentifier", "product", "phone",
          "deviceKey", "device_key", "device_id", "model_identifier", "codename", "displayName", "device_identifier")


def names(root=ROOT):
    rows = (Path(root) / "devices/unpublished.tsv").read_text(encoding="utf-8").splitlines()[1:]
    return [name for row in rows for name in row.split("\t") if name]


def pattern(root=ROOT, *, words=None, numbered=False):
    words = names(root) if words is None else words
    if not words:
        raise ValueError("empty unpublished device list")
    forms = [r"[-_ +]*".join(map(re.escape, word.split())) for word in words]
    end = r"(?![a-z0-9])" if numbered else r"(?![a-z]|-shuffle)"
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(forms) + r")s?" + end, re.I)


def identity(obj):
    if not isinstance(obj, dict):
        return ""
    return " ".join(str(obj.get(key, "")) for key in FIELDS)


def records(data):
    """One JSON document, or one per line (including archived attempts)."""
    try:
        found = [json.loads(data)]
    except ValueError:
        found = []
        for line in data.splitlines():
            try:
                found.append(json.loads(line))
            except ValueError:
                continue
    for obj in found:
        yield from obj if isinstance(obj, list) else [obj]


def is_trial(session):
    """Whether a SESSION.json is of a trial (dashboard_job.py --trial), whose results are never published here."""
    return isinstance(session, dict) and session.get("trial") is True


def trial_folder(folder):
    try:
        return is_trial(json.loads((Path(folder) / "SESSION.json").read_bytes()))
    except (OSError, ValueError):
        return False


def unpublished_sitting(folder, blocked=None):
    blocked = blocked or pattern()
    if blocked.search(folder.name):
        return True
    for path in folder.rglob("*"):
        if blocked.search(str(path.relative_to(folder))):
            return True
        if path.is_file() and (".json" in path.name or ".ndjson" in path.name):
            if any(blocked.search(identity(row)) for row in records(path.read_bytes())):
                return True
    return False
