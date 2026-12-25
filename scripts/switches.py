#!/usr/bin/env python3
"""switches — what this checkout may send out, publish or spend, and whether its post keeps back rows or whole sittings.

  ./bench autopilot --switches                                  # each switch, its value, the file that set it
  python3 scripts/switches.py [--checkout DIR] [--own KEY,...]  # the same; --own: exit 1 unless the checkout's
                                                                # own file turns every KEY on

Two files, docs/dashboard-autopilot-v1.md section 3:
  ops/autopilot/switch.json         committed: everything that leaves the machine or costs money is off
  ops/autopilot/switch.local.json   this checkout's own, ignored by git, read on top of it. A clone or another
                                    worktree does not have it, so it measures and keeps its results at home

A file of its own that is not valid JSON, names an unknown key or gives a key a value of the wrong kind turns
everything off, and every printout says so.
"""
import argparse
import collections
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SWITCH_REL = "ops/autopilot/switch.json"
OFF = {"push_bench": False, "push_page": False, "publish": False, "held_rows": False, "page_repo": None,
       "ddp_weekly": False, "ddp_max_sessions": 0, "beside_auto": False, "export_versions": False, "repeat_minutes": 0,
       "first_night_minutes": 0, "first_day_minutes": 0, "older_beside": False, "renew_lines": False}
NUMBERS = ("ddp_max_sessions", "repeat_minutes", "first_night_minutes", "first_day_minutes")      # 0 is off

# values: every key of OFF; source: {key: the file that set it, None = no file did}; state: "" when the checkout's
# own file was read, else why it turns nothing on
Switches = collections.namedtuple("Switches", "values source state")


def own_path(path):
    """The checkout's own file beside a switch file: switch.json -> switch.local.json."""
    root, ext = os.path.splitext(path)
    return f"{root}.local{ext}"


def fits(key, value):
    """Whether a key may hold this value: true or false; a path; a whole number of sessions or minutes; beside_auto also a list of names
    (scripts/release_road.py knows which)."""
    if key == "beside_auto" and isinstance(value, list):
        return all(isinstance(name, str) for name in value)
    if key == "page_repo":
        return isinstance(value, str) and bool(value.strip())
    if key in NUMBERS:
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0
    return isinstance(value, bool)


def read(path):
    """The switches of the checkout whose committed file is `path` (no file: all off) -> Switches. ValueError when
    the committed file does not parse; an own file at fault turns everything off instead."""
    values, source = dict(OFF), dict.fromkeys(OFF)
    try:
        with open(path) as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        raw = {}
    except (OSError, ValueError) as e:
        raise ValueError(f"switch unreadable: {path}: {e}")
    if not isinstance(raw, dict):
        raise ValueError(f"switch is not a JSON object: {path}")
    for key in OFF:
        if key in raw and fits(key, raw[key]):
            values[key], source[key] = raw[key], os.path.basename(path)
    own = own_path(path)
    name = os.path.basename(own)
    try:
        with open(own) as fh:
            mine = json.load(fh)
        if not isinstance(mine, dict):
            raise ValueError("not a JSON object")
        for key, value in mine.items():
            if key == "other_repository":
                import other_repository
                top = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(path))))
                r = other_repository.route(top, mine)
                if not r or r.error:
                    raise ValueError(r.error if r else "other_repository belongs in the checkout's own switch file")
                mine[key] = dict(value, path=str(r.path or ""), broken=r.broken)
                continue
            if key not in OFF:
                raise ValueError(f"unknown key {key}")
            if not fits(key, value):
                raise ValueError(f"{key} is {json.dumps(value)}")
    except FileNotFoundError:
        return Switches(values, source, f"this checkout has no {name}")
    except (OSError, ValueError) as e:
        return Switches(dict(OFF), dict.fromkeys(OFF, name), f"{name} is not valid ({' '.join(str(e).split())}): everything is off")
    values.update(mine)
    source.update(dict.fromkeys(mine, name))
    return Switches(values, source, "")


def why_off(path, key):
    """Why `key` is off here, in words, "" when it is on. Never raises: a ledger line must not get lost over it."""
    try:
        sw = read(path)
    except ValueError as e:
        return str(e)
    return "" if sw.values[key] else sw.state or (
        f"{os.path.basename(own_path(path))} leaves {key} {'at 0' if key in NUMBERS else 'off'}")


def not_sent(path):
    """The ledgers' words for a result that stays on this machine, "" when the bench push is on. The morning check reads them."""
    why = why_off(path, "push_bench")
    return f"not sent out: {why}" if why else ""


def text(value):
    if isinstance(value, list):
        return ", ".join(value) or "off"
    return {True: "on", False: "off", None: "none"}[value] if value is None or isinstance(value, bool) else str(value)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="bench autopilot --switches", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--checkout", default=ROOT, metavar="DIR", help="another checkout (default: this one)")
    ap.add_argument("--own", default="", metavar="KEY,...",
                    help="exit 1 unless the checkout's own file turns each of these on")
    args = ap.parse_args(argv)
    top = os.path.realpath(os.path.expanduser(args.checkout))
    wanted = [k for k in args.own.split(",") if k]
    unknown = set(wanted) - set(OFF) - {"other_repository"}
    if not os.path.isfile(os.path.join(top, "bench")) or unknown:
        ap.error(f"not a checkout of the bench: {top}" if not unknown
                 else f"--own: {', '.join(sorted(unknown))}: the keys are {', '.join(OFF)}")
    path = os.path.join(top, SWITCH_REL)
    try:
        sw = read(path)
    except ValueError as e:
        print(e)
        return 1
    print(f"switches of {top}")
    for key in OFF:
        print(f"  {key:<16}  {text(sw.values[key]):<4}  {sw.source[key] or 'set by no file'}")
    if "other_repository" in sw.values:
        print("  other_repository  " + ", ".join(sw.values["other_repository"]["devices"]) + "  " + sw.source["other_repository"]
              + (sw.values["other_repository"]["broken"] and f"  NOT USABLE, their runs wait: {sw.values['other_repository']['broken']}"))
    print(sw.state or f"{os.path.basename(own_path(path))} is valid")
    missing = [k for k in wanted if not sw.values.get(k) or sw.source[k] != os.path.basename(own_path(path))]
    if wanted:
        print(f"MISSING, not turned on by {os.path.basename(own_path(path))}: {', '.join(missing)}" if missing
              else f"OK, turned on by {os.path.basename(own_path(path))}: {', '.join(wanted)}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
