"""The falls of a changes.json (./bench digest) as ./bench bisect counts them, and the line that names the command for one of them.
Both stand here, so the number in the text is the number that the command reads."""
import json
import os
import re
import shlex

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
METRICS = {"decode_tps": "decode", "prefill_tps": "prefill"}
LAUNCHES = 10       # of the first session: each of the two builds once for its caches, then two rounds of two launches each
LAUNCH_S = 20       # one launch of the lists' rows takes 10 to 25 s; most of a session are the rests


def falls(data):
    """The falls of LiteRT-LM's speeds, in the order of their numbers. Decided = scripts/changed.py called it, now (cells) or in an earlier
    run and it still holds (still): the item is measured side by side, and slower."""
    return [dict(c, decided=kind != "open" and c.get("measured") == "side by side" and c.get("direction") == "slower")
            for kind in ("cells", "still", "open") for c in data.get(kind, ())
            if c.get("runtime") == "LiteRT-LM" and c.get("metric") in METRICS and (c.get("change_pct") or 0) < 0]


def refusal(c, path):
    """Why this fall of the file cannot be searched, "" when it can."""
    row = ((c.get("cell") or {}).get("row") or "").split("#", 1)[0].strip()
    if not row:
        return f"{path} does not say which row of which list this is, and it is not guessed: name it, <cells file>:<line>"
    if row.split()[:2] != ["android", "litert-lm"]:
        return f"only rows of LiteRT-LM on Android can be searched: {row}"
    if c.get("own_build"):
        return f"the newer side is a build of your own ({c['own_build']}): there is no range of releases to search"
    return ""


def route_of(device):
    """The --route to the phone that a number came from, "" where no list of phones names it."""
    def phones(*path):
        with open(os.path.join(ROOT, *path), encoding="utf-8") as fh:
            return json.load(fh)
    if lab := re.search(r" \(DDP (.+)\)$", device):
        return f"ddp:{lab[1]}" if isinstance(phones("android", "ddp", "devices.json").get(lab[1]), dict) else ""
    return next((f"adb:{key}" for key, dev in phones("ops", "dashboard-v1", "schedule.json")["devices"].items()
                 if isinstance(dev, dict) and dev.get("platform") == "android" and dev.get("identifier") == device), "")


def minutes(row):
    """About how long the first session of this row holds the phone (routes.Phone.leg and Ddp.plan count it from the row's own records)."""
    rest = int((re.findall(r" cooldown=(\d+)", row) or [45])[0])
    return round((LAUNCHES * (LAUNCH_S + rest + 10) + 300) / 60)


def typed(path):
    """A path as a person types it beside ./bench: from the checkout, else from the home folder, which it does not name, else whole."""
    path = os.path.abspath(path)
    for base, start in ((ROOT, ""), (os.path.expanduser("~"), "~/")):
        if path.startswith(base + os.sep):
            return start + shlex.quote(os.path.relpath(path, base))
    return shlex.quote(path)


def line(data, cell, at):
    """What to type after this change of the changes.json `data`, "" where the tool cannot search it. at = that file, as typed()."""
    found = falls(data)
    number = next((n for n, c in enumerate(found, 1) if all(c.get(k) == v for k, v in cell.items())), None)
    c = found[number - 1] if number else {}
    route = route_of(c["device"]) if c.get("decided") and not refusal(c, at) and c["before"]["version"] != c["now"]["version"] else ""
    if not route:
        return ""
    billed = route.startswith("ddp:")
    return (f"Which change in {c['now']['version']} made it slower? This prints the plan of a search{' and its price, and bills nothing' if billed else ''}; "
            f"without --dry-run the search starts, first with about {minutes(c['cell']['row'])} {'billed phone minutes' if billed else 'minutes on this phone'}: "
            f"./bench bisect {at}:{number} --route {route} --dry-run")
