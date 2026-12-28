#!/usr/bin/env python3
"""repeat_moved — a new version's first night on a phone, and what one night changed is measured again on the next that has room.

  python3 scripts/repeat_moved.py plan [--device KEY] [--at "YYYY-MM-DD HH:MM"] [--minutes N]   per phone: what waits for another night,
                                                                                  why, and what tonight would take of it

It changes nothing. The runs are made by a phone's own firing after its week (scripts/dashboard_job.py own_firing ->
firing() here), their model files are sent by its evening step (evening_turns -> evening()); the switch is "repeat_minutes"
of ops/autopilot/switch.json, the minutes a phone and night, 0 as committed: off. docs/dashboard-recurring-job-v1.md §20.

One night's change of a new version stays "one night so far" (scripts/changed.py) until the weekly run comes round. A row
of a phone's weekly lists is due when a newer version of its runtime has been measured
- on one night, and that night showed a change of MOVED percent or more in either direction, or cannot judge (a place where one
  version alone has doubled or halved), or
- on two nights that do not say the same.
A night with fewer than three counted runs (changed.tells) can ask for the next one but is not one of the two: a row of
the engine's own benchmark spends the first of its three runs on building the cache of a new LiteRT-LM build (three_counted).
Never after a third night of any kind. "A newer version" is a line beside the pinned one (beside=<tag>), measured in the same session, or the
pinned line itself after the pin has moved, held against the last night of the version before it. Nights are cut by
changed.nights, and it does not matter which run brought one: a weekly run that comes first takes the row off the list.

The first night (first_pairs, the switch "first_night_minutes", 0 as committed: off). A list that has run this week does not run
again for a line added since. The lines of a new version that no night has measured, and that no list has which still runs in the
same night, are measured in a sitting of their own before the week's (campaign suffix "repeat-first"), each with its pinned line:
the page's first table first, whole pairs only, on FIRST_NIGHTS nights a version. The evening chooses them, counts the week's
lists behind them and sends their files; the night makes that list. What it does not reach comes with its lists.

Before the rows that moved come the pairs that the phone's week has no place for or that are open (release_road.wanted, the files
logs/releases/WANTED.tsv and WANTED-<writer>.tsv). Of their columns this script reads phone, until, cells, pinned and beside. A pair gets its first night
here, the first wanted first, and the next ones by the rule above: enough() says when it needs no other. One that has no place
tonight stays and is asked again every night up to the day in `until`. They stand in no weekly list, so they never move the week's
order.

What is due is read from the records every time, so no list can lose an entry; logs/dashboard-job/repeats.json has only what
the records do not say: the nights that had no room, and the tries that ended without a number. Without the file nothing is
lost but those counts.

A repeat is one sitting a night and phone (campaign suffix "repeat", its own anchor phase) over a generated list,
logs/dashboard-job/repeat-<date>-<phone>.cells: the session anchor row, as in a weekly list, then each pair, both lines as the weekly list
has them, in the other order than the night before, launch by launch in turn (android/bench/run_campaign.py), without the
gate's block re-runs, which would take the pair apart. It is stopped when the switch's minutes are over, counted from the
beginning of its anchor phase.
The week comes first: nothing starts while a weekly run or a retake could still start, no copy on the phone goes for a
repeat, and where the week still lacks a run it is over before the phone's next firing. It comes before the runs that
fill the page's open cells. A row that found no room on WAIT_NIGHTS nights is told once; a row whose repeat ended TRIES
times without a number is told once and left to the weekly run.
"""
import argparse
import collections
import contextlib
import datetime
import fcntl
import inspect
import json
import os
import re
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from bench_common import VERSION_NIGHT  # noqa: E402
import beside_guard  # noqa: E402
import changed  # noqa: E402
import count_moves  # noqa: E402
import dashboard_plan  # noqa: E402
import hold_eta  # noqa: E402
import list_copy  # noqa: E402
import regression_watch  # noqa: E402
import switches  # noqa: E402
from render_dashboard import ctx_key, is_beside_capture, load_cells, same_file  # noqa: E402
from validate_cells import is_release  # noqa: E402

SWITCH_KEY, FIRST_KEY, DAY_KEY = "repeat_minutes", "first_night_minutes", "first_day_minutes"
FIRST_FOR = "first_night_for"       # a phone's key in the schedule: the runtimes whose new versions get a first night; without it all do
MOVED = 3.0                 # percent, the median of a night: changed.MORE_NIGHTS, what every one of several nights has to show
PLANNED = 0.9               # the share of the switch's minutes a list is made for: the lengths are medians
NIGHTS = 3                  # the most nights a change gets, whatever they say
FIRST_NIGHTS = 2            # first nights that one version gets on a phone; what they do not reach comes with its lists
RUNS = 3                    # the launches of a line that names none (android/bench/run_campaign.py)
WAIT_NIGHTS = 3             # nights without room until it is told
TRIES = 2                   # repeats of one night that ended without a number
STATE = "repeats.json"
KIND = "repeat"             # the campaign suffix and the ledger's device column: repeat-<phone>
FIRST = "repeat-first"      # the campaign suffix of a first night; its ledger lines stand under repeat-<phone> too
DAY = "repeat-day"          # the same of a block on the day a version's lines came (day)
FIRST_WORDS, DAY_WORDS = "first night", "first day"
WORDS = {KIND: "repeat", FIRST: FIRST_WORDS, DAY: DAY_WORDS}
DAY_TRIES = 2               # blocks a phone gives on one day
DAY_SPARE = datetime.timedelta(minutes=10)      # before the phone's next booking a block is over by this much
DAY_STALE = datetime.timedelta(minutes=2)       # a look by day that took longer (it fetched a build) is made again: its times are old
TIMING = "a timing run uses this computer, and files are to be sent"
LIST_RE = re.compile(r"^(repeat(?:-first|-day)?)-\d{4}-\d\d-\d\d-(.+)\.cells$")
TIME_RE = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d|24:00")
SPEEDS = ("decode", "prefill")
SNAPDRAGON = "-snapdragon"  # behind a release: llama.cpp's Android file for Snapdragon chips

# a row that is due: new / old are the lines as the weekly list has them (old: None after a pin move), nights how many it has,
# why in words, rank its place in the queue (smaller first), release the newer version it is about, wanted: a pair of no weekly
# list (file: the list it would belong to), first: its one night so far was a first night (first_pairs)
Due = collections.namedtuple("Due", "id name file catalog new old nights why rank release wanted first", defaults=(False, False))


TOO_LONG = "fits into no night of this phone"        # the first words of why a row is never chosen (choose)


def is_list(path):
    return bool(LIST_RE.match(os.path.basename(path)))


def is_campaign(name):
    """A repeat's campaign: never a session of the phone's week, whatever it left behind."""
    return bool(VERSION_NIGHT.search(name))


def is_first(name):
    """The campaign of a first night (first_pairs), or of the block by day that measured the same pairs."""
    return is_campaign(name) and VERSION_NIGHT.search(name)[1] is not None


def minutes_on(dj, dev=None, what=SWITCH_KEY):
    """The minutes this checkout gives repeats in a phone's night (its own ops/autopilot/switch.local.json), or with FIRST_KEY the pairs
    of a first night; 0: none are made. With it on, a phone whose entry in the schedule (`dev`) has minutes of its own has those."""
    try:
        minutes = switches.read(dj.SWITCH).values[what]
    except ValueError:
        return 0
    return minutes and (dev or {}).get(what, minutes)


# ---------------------------------------------------------------- what is due

def lines_of(dj, schedule, dev):
    """The phone's weekly rows -> [(cells file, its catalog, the cell, the line as written)], in the order of its week. A list that runs one
    version beside itself has no newer version to measure again, and in a list made here its rows would be in the tables."""
    out, files = [], [e["cells"] for e in dashboard_plan.plan_entries(dev)] or [schedule["cells"]]
    key, token = dj.device_key_of(dev), dj.PLATFORM_TOKEN[dev["platform"]]
    for path in (f for f in dict.fromkeys(files) if not list_copy.spread_words(f, dj.ROOT)):
        with open(os.path.join(dj.ROOT, path), encoding="utf-8") as fh:
            text = fh.read().split("\n")
        catalog = dj.entry_catalog(dev, path)
        out += [(path, catalog, c, text[c["line"] - 1].rstrip("\r")) for c in load_cells(os.path.join(dj.ROOT, path))
                if c["platform"] == token and not c["exclude"] and key not in c["exclude_on"]]
    return out


def slot(c):
    """What a line and the line beside it have in common: everything but the build and the release."""
    opts = {k: v for k, v in c["opts"].items() if k not in ("beside", "engine-build", "anchor", "exclude-on")}
    return (c.get("base_arm", c["arm"]), c["model_id"], c["task"], tuple(sorted(opts.items())))


def start_of(rows):
    return min(t for t in map(count_moves.timestamp, rows) if t is not None)


def sessions_of(dj, dev, rows, admitted):
    """{(arm, model, task): {campaign: [summary row]}} of the phone's admitted dashboard sessions, anchor phases left out."""
    out = collections.defaultdict(lambda: collections.defaultdict(list))
    for r in rows:
        if (r["device"] == dev["identifier"] and dj.DASHBOARD_CAMPAIGN in r["campaign"]
                and not re.search(dj.ANCHOR_CAMPAIGN_RE, r["campaign"]) and admitted.get(r["campaign"], True)
                and count_moves.timestamp(r) is not None):
            out[r["runtime"], r["model_id"], r["task"]][r["campaign"]].append(r)
    return out


def rows_of(c, rows):
    """The rows among `rows` (one session's, of the line's arm, model and task) that the line's cell can own, whichever build
    ran them: its context, its model file, its form (warm or cold)."""
    return [r for r in rows if (not c["context_tokens"] or ctx_key(r.get("context_tokens")) == c["context_tokens"])
            and same_file(c["platform"], c["model_id"], c["opts"].get("file"), r.get("model_file"))
            and ("__warm" in os.path.basename(r.get("source") or "")) == (c["opts"].get("regime") == "warm")]


def side(rows):
    """{speed: its counted runs} (count_moves.side), or None where they cannot be read as one measurement."""
    try:
        return count_moves.side(rows) if rows else None
    except (ValueError, KeyError, ZeroDivisionError):
        return None


def one(rows, column):
    """The one value the rows have in a column, else None."""
    values = {r.get(column) or "" for r in rows}
    return values.pop() if len(values) == 1 else None


def release_of(version):
    """The release a record's version is: llama.cpp's pinned rows on its Android file for Snapdragon chips are stamped <release>-snapdragon, a newer
    release beside them with the release alone, on the same kind of file (validate_cells.stamped_release)."""
    return version.removesuffix(SNAPDRAGON) if version else version


def kind_of(dj, rows):
    """Which of llama.cpp's two Android files `rows` ran, True for the one for Snapdragon chips, or None when it was not one of them alone: as each
    record says it (conditions.engineBuild), never by the version's name where the record can be read and has it."""
    found = set()
    for r in rows:
        try:
            with open(os.path.join(dj.ROOT, r["source"]), encoding="utf-8") as fh:
                build = json.load(fh)["conditions"].get("engineBuild")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            build = None
        found.add(str(build or r["engine_version"] or "").endswith(SNAPDRAGON))
    return found.pop() if len(found) == 1 else None


def beside_nights(c, tag, sessions, before=None):
    """[(start, old side, new side, session)] of the sessions that measured the cell's pinned line and release `tag` beside it (`before`:
    only where the pinned one was that version)."""
    out = []
    for rows in sessions.values():
        mine = rows_of(c, rows)
        new = [r for r in mine if is_beside_capture(c["platform"], r["runtime"], r["model_id"], r["task"], r.get("source"))
               and is_release(r["engine_version"], tag)]
        old = [r for r in mine if not is_beside_capture(c["platform"], r["runtime"], r["model_id"], r["task"], r.get("source"))
               and not is_release(r["engine_version"], tag)]
        if new and old and (before is None or release_of(one(old, "engine_version")) == before):
            a, b = side(old), side(new)
            if a and b:
                out.append((start_of(new + old), a, b, rows[0]["campaign"]))
    return out


def pinned_version(dj, c):
    """The version the line would run today: its engine-build= label's, else the runtime's pin (android/engine-pins.json)."""
    with open(os.path.join(dj.ROOT, "android", "engine-pins.json"), encoding="utf-8") as fh:
        pin = json.load(fh)["android_pins"].get(c["runtime"])
    label = c["opts"].get("engine-build") or pin
    return label.split("-")[0] if label else None


def system_of(dj, rows):
    """(Android's version, its security patch) of the phone as the rows' records name it, or None when they name more than one, one of
    them names none, or it cannot be read. The summary has no patch."""
    found = set()
    for source in {r["source"] for r in rows}:
        try:
            with open(os.path.join(dj.ROOT, source), encoding="utf-8") as fh:
                device = json.load(fh)["device"]
            found.add((device["systemVersion"], device["securityPatch"]))
        except (OSError, ValueError, KeyError, TypeError):
            return None
    return found.pop() if len(found) == 1 and all(next(iter(found))) else None


def pin_nights(dj, c, sessions):
    """(the version the pinned line runs, [(start, old side, new side, session)], why a session of it is held against none, or "") since the
    pin moved to it, or (None, [], ""): every session of it is held against the last one of the version before, and the nights it ran
    beside that one count too. A session of another task text, another way of measuring or another model file is no comparison, nor is
    one on another system of the phone: what an update of the phone changed is not the engine's. Then only a night that ran both
    versions side by side says something."""
    points = []
    for rows in sessions.values():
        mine = [r for r in rows_of(c, rows)
                if not is_beside_capture(c["platform"], r["runtime"], r["model_id"], r["task"], r.get("source"))]
        version = release_of(one(mine, "engine_version")) if mine else None
        if version:
            points.append((start_of(mine), version, mine))
    points.sort(key=lambda p: p[0])
    first = next((i for i in range(len(points) - 1, 0, -1) if points[i - 1][1] != points[-1][1]), None)
    if first is None or points[-1][1] != pinned_version(dj, c):     # or it has not run since the pin moved
        return None, [], ""
    (_, before, old), version, out, no = points[first - 1], points[-1][1], [], ""

    def files(rows):
        return regression_watch.point_files(dj.ROOT, {"sources": sorted({r["source"] for r in rows})})
    was, a, on, kind = files(old), side(old), system_of(dj, old), kind_of(dj, old)
    for start, _, new in points[first:]:
        if a and all(one(old, k) is not None and one(old, k) == one(new, k) for k in ("prompt_version", "harness_stamp")) \
                and regression_watch.file_change(was, files(new)) is None:
            now = system_of(dj, new)
            if now is None or now != on:
                no = (f"the phone's system changed with it (Android {on[0]}, patch {on[1]}, to {now[0]}, {now[1]})" if on and now else
                      "its records do not name one system of the phone for each version")
                continue
            if kind is None or kind_of(dj, new) != kind:
                no = "the phone took another of llama.cpp's two Android files with it"
                continue
            b = side(new)
            if b:
                out.append((start, a, b, new[0]["campaign"]))
    return version, out + beside_nights(c, version, sessions, before), no


def by_night(measured):
    """The last measurement of every night, in the order of the nights (changed.nights)."""
    measured = sorted(measured, key=lambda m: m[0])
    return list(dict(zip(changed.nights([m[0] for m in measured]), measured)).values()) if measured else []


def says(old, new):
    """What one night says of a change, as every one of several nights has to show it: 1, -1 or 0."""
    pct = changed.percent(old, new)
    return changed.apart(old, new) if pct is not None and abs(pct) > changed.MORE_NIGHTS else 0


def judge(device, c, nights):
    """(why the row is measured on another night, or "", its weight: how far the change goes beyond what the place moves by itself,
    whether one night calls it a loss) from its nights [(start, old, new, session)], the first ones first."""
    arm, why, weight, loss = c.get("base_arm", c["arm"]), [], 0.0, False
    for speed in SPEEDS:
        seen = [(start, old.get(speed), new.get(speed)) for start, old, new, _ in nights]
        seen = [m for m in seen if m[1] and m[2]]
        telling = [m for m in seen if changed.tells(*m[1:])]
        if not seen or not telling and len(seen) > 1:       # with too few counted runs on two nights the row has always too few
            continue
        at = (telling or seen)[0]
        where = device, changed.processor(c["platform"], arm), changed.runtime(arm), c["task"], speed
        limit, first, pct = changed.place_limit(*where), changed.verdict([at], c["platform"], where), changed.percent(*at[1:])
        # on a computer's place without a count of its own one session cannot judge a release (docs/dashboard-recurring-job-v1.md, section 23)
        unknown = c["platform"] in ("windows", "linux") and not changed.known(*where)
        if abs(pct) < MOVED and limit < changed.DOUBLED and not unknown:
            continue
        if len(telling) < 2:
            why.append(f"{speed} {pct:+.1f} %" + (f" on fewer than {changed.MIN_RUNS} counted runs" if not telling else
                                                  ", one night cannot judge it" if first["open"] or unknown else ""))
        elif len(telling) == 2 and says(*telling[0][1:]) != says(*telling[1][1:]):
            why.append(f"{speed} {pct:+.1f} % and {changed.percent(*telling[1][1:]):+.1f} %: the two nights disagree")
        else:
            continue
        weight = max(weight, changed.swing(*at[1:]) / limit)
        loss = loss or first["sign"] < 0
    return "; ".join(why), weight, loss


def counts(night):
    """Whether one night [(start, old, new, session)] has enough counted runs to say anything of one speed."""
    return any(changed.tells(night[1].get(speed), night[2].get(speed)) for speed in SPEEDS)


def judge_wanted(device, c, nights):
    """judge() for a pair of no weekly list: no weekly run comes for it, so it also needs a night that counts at all."""
    if len(nights) < NIGHTS and not any(map(counts, nights)):
        return "no night of it counts yet" if nights else "no night yet", 0.0, False
    return judge(device, c, nights) if len(nights) < NIGHTS else ("", 0.0, False)


def pair_cells(pairs):
    """[(pinned line, beside line)] -> [(the cell of the pinned one, of the beside one)]."""
    with tempfile.TemporaryDirectory(prefix="repeat-") as folder:
        path = os.path.join(folder, "pairs.cells")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("".join(f"{line}\n" for pair in pairs for line in pair))
        cells = {c["line"]: c for c in load_cells(path)}
    return [(cells[2 * i + 1], cells[2 * i + 2]) for i in range(len(pairs))]


def enough(dj, schedule, key, dev, pinned, beside, at, rows=None, admitted=None):
    """Whether a pair of lines (the pinned one, the one beside it) needs no other night after those that began before `at` (naive
    local) on the phone: it has a night that counts, and the rule for what is due asks for no other. False without a night."""
    rows = dj.load_rows() if rows is None else rows
    (_, c), = pair_cells([(pinned, beside)])
    mine = sessions_of(dj, dev, rows, dj.load_admission() if admitted is None else admitted)
    nights = beside_nights(c, c["opts"]["beside"], mine.get((c["base_arm"], c["model_id"], c["task"]), {}))
    nights = by_night([n for n in nights if n[0] <= at.astimezone()])
    return bool(nights) and not judge_wanted(dev["identifier"], c, nights)[0]


def wanted_pairs(dj, dev, at, lines, bad=None):
    """The pairs of a new version without a place in the phone's week (release_road.wanted) -> [(the list it would belong to, its catalog,
    the beside line's cell, that line, the pinned line)], the first wanted first. One that `lines` (lines_of) has by now is left
    out. Without the module or its file there are none. What cannot be read, the file or a pair of it, is left out and named, in the log and
    in `bad`; the other pairs stand."""
    out, bad = [], [] if bad is None else bad

    def left_out(what, e):
        bad.append(f"{what} cannot be read: {type(e).__name__}: {dj.one_line(e, 200)}")
        dj.log(f"WARN repeat: {bad[-1]}")
    try:
        try:
            import release_road
        except ModuleNotFoundError as e:
            if e.name != "release_road":
                raise
            return []       # this checkout has no such list
        asked, wrong = (dj.ROOT, dj.device_key_of(dev), at.date()), []
        # one that names the lines it could not read says so here; an older one writes them into the log itself
        named = "bad" in inspect.signature(release_road.wanted).parameters
        pairs = release_road.wanted(*asked, bad=wrong) if named else release_road.wanted(*asked)
        for words in wrong:
            bad.append(f"the list of the wanted pairs: {dj.one_line(words, 200)}")
            dj.log(f"WARN repeat: {bad[-1]}")
    except Exception as e:  # noqa: BLE001 — the rows of the week's lists do not wait for it
        left_out("the list of the wanted pairs", e)
        return []
    weekly = {(slot(c), c["opts"].get("beside")) for _, _, c, _ in lines}
    for n, p in enumerate(pairs, 1):
        try:
            ((_, c),) = pair_cells([(p["pinned"], p["beside"])])
            if (slot(c), c["opts"]["beside"]) not in weekly:
                out.append((p["cells"], dj.entry_catalog(dev, p["cells"]), c, p["beside"], p["pinned"]))
        except Exception as e:  # noqa: BLE001 — one that cannot be read costs no other
            left_out(f"wanted pair {n} ({dj.one_line(p.get('beside') if isinstance(p, dict) else p, 120)})", e)
    return out


def wanted_models(dj, schedule, dev, now=None):
    """The model files of the pairs that are still wanted on the phone and can still run there, as dashboard_job.android_models_of
    names them: what is cleared at the end of a sitting leaves them for the next night. A run of the week that lacks room takes
    them all the same (leftovers). A fault here keeps nothing."""
    minutes, key = minutes_on(dj, dev), dj.device_key_of(dev)
    if not minutes or dev["platform"] != "android":
        return set()
    try:
        dues = [d for d in due(dj, schedule, key, dev, (now or datetime.datetime.now()) + datetime.timedelta(days=1)) if d.wanted]
        with state(dj, key, write=False) as mine:
            dues = open_ones(mine, dues, minutes)[0]
        with tempfile.TemporaryDirectory(prefix="repeat-") as folder:
            path = os.path.join(folder, "wanted.cells")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("".join(f"{line}\n" for d in dues for line in (d.old, d.new)))
            return dj.android_models_of(path, dev) if dues else set()
    except Exception as e:  # noqa: BLE001 — see above
        dj.log(f"WARN repeat: the models of the wanted pairs are not kept: {type(e).__name__}: {dj.one_line(e)}")
        return set()


def due(dj, schedule, key, dev, at, rows=None, admitted=None, wanted=True, left=None, bad=None):
    """The rows of phone `key` that are due in a night whose sitting starts at `at` (naive local), first the ones to measure first:
    the wanted pairs without a night that counts (not with `wanted` False: the rows of the week's lists alone), then a release
    beside the pin before a moved pin, a loss that one night calls before the others, then by weight. A row whose last
    night began less than changed.NEW_NIGHT hours before is this night's own. `left` (a list) gets a line for every moved pin that is
    held against no night of the version before."""
    rows = dj.load_rows() if rows is None else rows
    sessions = sessions_of(dj, dev, rows, dj.load_admission() if admitted is None else admitted)
    lines, out, seen = lines_of(dj, schedule, dev), [], set()
    standing = {}
    for path, catalog, c, line in lines:
        if not c.get("base_arm"):
            standing.setdefault(slot(c), (path, c, line))
    asked = [(*pair, True) for pair in wanted_pairs(dj, dev, at, lines, bad)] if wanted else []
    for path, catalog, c, line, old, extra in asked + [(*x, None, False) for x in lines]:
        arm, tag = c.get("base_arm", c["arm"]), c["opts"].get("beside")
        mine = sessions.get((arm, c["model_id"], c["task"]), {})
        if extra:
            nights = beside_nights(c, tag, mine)
        elif tag:
            pinned = standing.get(slot(c))
            if pinned is None:
                continue
            old, nights = pinned[2], beside_nights(c, tag, mine)
        else:
            old, (tag, nights, no) = None, pin_nights(dj, c, mine)
            if no and left is not None:
                left.append(f"{c['model_id'].split('/')[-1]} {arm} {c['task']} {tag}: {no}")
        what = (*slot(c), tag)
        nights = by_night(nights)
        if not nights and not extra or len(nights) >= NIGHTS or what in seen:
            continue
        if nights and at.astimezone() - nights[-1][0] < datetime.timedelta(hours=changed.NEW_NIGHT):
            continue
        why, weight, loss = (judge_wanted if extra else judge)(dev["identifier"], c, nights)
        if not why:
            continue
        seen.add(what)
        words = [arm, c["model_id"], c["task"], *(f"{k}={v}" for k, v in what[3] if k in ("file", "context-tokens", "regime"))]
        name = f"{c['model_id'].split('/')[-1]} {arm} {c['task']} {tag}"
        fresh = extra and not any(map(counts, nights))
        out.append(Due(" ".join([*words, tag, f"since {nights[0][0]:%Y-%m-%d}" if nights else "wanted"]), name, path, catalog, line, old, len(nights), why,
                       (0, len(out)) if fresh else (1, not extra, old is None, not loss, -weight), tag, extra,
                       len(nights) == 1 and is_first(nights[0][3])))
    return sorted(out, key=lambda d: d.rank)


def one_launch_more(line):
    """A line with one launch more than it says."""
    row, mark, rest = line.partition("#")
    said = re.search(r"(?<=\sruns=)\d+", row)
    row = f"{row[:said.start()]}{int(said[0]) + 1}{row[said.end():]}" if said else f"{row.rstrip()} runs={RUNS + 1}{' ' * bool(mark)}"
    return row + mark + rest


def page_tables(dj):
    """The page's tables, the first one first (standings.TASK_ORDER). A checkout whose page code cannot be loaded has its lists' own order: the
    weekly job does not stop for it."""
    folder = os.path.join(ROOT, "scripts", "history_page")
    sys.path += [folder] if folder not in sys.path else []
    try:
        import standings
        return standings.TASK_ORDER
    except Exception as e:  # noqa: BLE001 — see above
        dj.log(f"WARN {FIRST_WORDS}: the order of the page's tables cannot be read: {type(e).__name__}: {dj.one_line(e)}")
        return ()


def first_pairs(dj, schedule, key, dev, at, without=(), rows=None, admitted=None, by_day=False):
    """([Due] of the lines beside the pinned ones, in the phone's weekly lists or wanted without a place there (wanted_pairs), that no night
    has measured, the first ones to measure first, {release: (its lines on the phone, those a night has measured)}), for a night whose
    sitting starts at `at` (naive local). None is due
    that a list of `without` has: the lists that run in the same night bring their lines themselves. None either once the version had
    FIRST_NIGHTS such nights: the rest comes with its lists. In the order of the page's tables
    (standings.TASK_ORDER), in each the wanted pairs first, which no list of the week brings, then in the order of the lists; where there are pairs on more than one processor, the first two are on two. A night takes hours from the week's lists, so it is for the runtimes of FIRST_FOR alone, and not for a
    version of which a pair was measured whole by day on this phone; `by_day`: the pairs are for a block by day, which is for all."""
    rows = dj.load_rows() if rows is None else rows
    sessions = sessions_of(dj, dev, rows, dj.load_admission() if admitted is None else admitted)
    lines, standing, comes, asked, of = lines_of(dj, schedule, dev), {}, set(), {}, collections.defaultdict(lambda: [0, 0])
    for path, _, c, line in lines:
        if not c.get("base_arm"):
            standing.setdefault(slot(c), line)
        elif path in without:
            comes.add((*slot(c), c["opts"]["beside"]))
    had, tasks, served = set(), page_tables(dj), set()
    for of_ in sessions.values():
        for name, mine in of_.items():
            if is_first(name) and VERSION_NIGHT.search(name)[1] == "-first":        # a block by day takes none of its nights
                had |= {(name, r["engine_version"]) for r in mine}
    for n, (path, catalog, c, line, pinned) in enumerate([(*x, standing.get(slot(x[2]))) for x in lines] + wanted_pairs(dj, dev, at, lines)):
        tag, what = c["opts"].get("beside"), (*slot(c), c["opts"].get("beside"))
        if not tag or what in asked or pinned is None:
            continue
        every = beside_nights(c, tag, sessions.get((c["base_arm"], c["model_id"], c["task"]), {}))
        asked[what], nights = None, by_night(every)
        served |= {tag for *night, name in every if counts(night) and is_campaign(name) and VERSION_NIGHT.search(name)[1] == "-day"}
        of[tag][0] += 1
        of[tag][1] += any(map(counts, nights))
        if any(map(counts, nights)) or max(len(nights), len({name for name, version in had if is_release(version, tag)}) + NIGHTS - FIRST_NIGHTS) >= NIGHTS or what in comes or nights and at.astimezone() - nights[-1][0] < datetime.timedelta(
                hours=changed.NEW_NIGHT):
            continue
        task = tasks.index(c["task"]) if c["task"] in tasks else len(tasks)
        words = [c["base_arm"], c["model_id"], c["task"], *(f"{k}={v}" for k, v in what[3] if k in ("file", "context-tokens", "regime"))]
        asked[what] = (c, Due(" ".join([*words, tag, "first"]), f"{c['model_id'].split('/')[-1]} {c['base_arm']} {c['task']} {tag}", path, catalog, line,
                              pinned, len(nights), "no night yet" if not nights else "no night of it counts yet", (task, n < len(lines), n), tag, n >= len(lines)))
    out = sorted((x for x in asked.values() if x and (by_day or x[1].release not in served and x[0]["runtime"] in dev.get(FIRST_FOR, [x[0]["runtime"]]))),
                 key=lambda x: x[1].rank)
    place = [changed.processor(c["platform"], c["base_arm"]) for c, _ in out]
    other = next((n for n, p in enumerate(place) if p != place[0]), 0)
    if other > 1:
        out.insert(1, out.pop(other))
    return [d for _, d in out], {release: tuple(n) for release, n in of.items()}


_FIRSTS = {}    # first_nights()'s answers of this process


def first_nights(dj, dev, day, releases):
    """{release: {day on which a night began: True}} of the first nights before `day` in which a pair of one of `releases`, those that the
    phone's lists have, had a run. The week's order asks it (dashboard_job.release_first): such a night is one of the release's own, whichever
    lists ran in it too. {} with the switch off; a fault leaves the order as it is without them."""
    if not minutes_on(dj, dev, FIRST_KEY) or dev["platform"] != "android":
        return {}
    what = (dj.LOG_DIR, dev["identifier"], day, frozenset(releases), os.stat(path).st_mtime_ns if os.path.exists(path := os.path.join(dj.ROOT, "results", "summary", "device-runs.csv")) else 0)
    if what not in _FIRSTS:
        out = collections.defaultdict(dict)
        try:
            for row, of in sessions_of(dj, dev, dj.load_rows(), dj.load_admission()).items():
                for name, mine in of.items():
                    if is_campaign(name) and VERSION_NIGHT.search(name)[1] == "-first":
                        night = dj.begun_on(min(count_moves.timestamp(r) for r in mine))
                        for r in mine:
                            if night < day and is_beside_capture("android", *row, r["source"]):
                                out.update({rel: {**out[rel], night: True} for rel in releases if is_release(r["engine_version"], rel)})
        except Exception as e:  # noqa: BLE001 — a first night never costs the week its order
            dj.log(f"WARN {FIRST_WORDS}: the week's order is asked without the first nights: {type(e).__name__}: {dj.one_line(e)}")
        _FIRSTS[what] = dict(out)
    return _FIRSTS[what]


def own_night(dj, schedule, key, dev, at, dues, can=None):
    """Those of `dues` whose release has the night that begins at `at` for its own (dashboard_job.release_turn): it may belong to a list that
    waited, or the lists of every week need it. A pair that no list of the week has is no part of that order: it goes in every night that
    is not such a list's. `can`: plan_left's."""
    if not dues:
        return dues
    turn = dj.release_turn(schedule, key, dev, at.astimezone(), can)
    return [d for d in dues if release_of(d.release) in map(release_of, turn.due) or (d.wanted and turn.moved is None)]


def left_to_list(dj, schedule, key, dev, at, dues):
    """`dues` without the rows of a first night whose list the week of `at` still lacks: that run is their second night."""
    if not any(d.first for d in dues):
        return dues
    coming = set(dj.week_files(schedule, key, dev, at)[1])
    return [d for d in dues if not d.first or d.file not in coming]


_OWED = {}      # owed()'s answers of this process


def owed(dj, schedule, key, dev, night, sessions):
    """{list: {release}}: the newer versions the phone's lists owe another night of, as the nights before `night` (the day it
    began) left them; {} with the switch off, and on a phone without `first_when_due` in the schedule. The week's order asks it (dashboard_job.release_first), for tonight and for the
    earlier nights of the week, so it is read once a night and state of the phone (`sessions`: device_sessions of it). A fault
    here leaves the week's order as it is without repeats."""
    if not dev.get("first_when_due") or not minutes_on(dj) or dev["platform"] != "android":
        return {}
    what = (dj.LOG_DIR, key, night, len(sessions), max(sessions, default=None))
    if what not in _OWED:
        out = collections.defaultdict(set)
        try:
            noon = datetime.datetime.combine(night, datetime.time(12)).astimezone()
            rows = [r for r in dj.load_rows() if r["device"] == dev["identifier"] and (count_moves.timestamp(r) or noon) < noon]
            for d in due(dj, schedule, key, dev, noon + datetime.timedelta(hours=14), rows, wanted=False):
                out[d.file].add(d.release)
        except Exception as e:  # noqa: BLE001 — a repeat never costs the week its order
            dj.log(f"WARN repeat: the week's order is asked without what is due: {type(e).__name__}: {dj.one_line(e)}")
        _OWED[what] = dict(out)
    return _OWED[what]


# ---------------------------------------------------------------- what the records do not say

@contextlib.contextmanager
def state(dj, key, write=True):
    """{"made": the last night that made a repeat, "brought": [entries of the phone's models/ that came with one], "unread": the last night that
    named what cannot be read, "first": {"night", "ids": [row id], "why", "made": night, "told": night} what the evening chose for a first night, or why none, the last
    night that made one, and the last whose reason was said, "day": {"date", "tries"} the blocks by day of the last day that had one, "rows": {row id: {"waits": [nights], "told": night, "tries": [{"night", "nights", "campaign", "ok"}], "long": the
    minutes it does not fit into, else 0}}} of one phone, written back at the end. A file that cannot be read is put aside: all it
    had is counted anew."""
    fresh = {"made": "", "brought": [], "rows": {}, "unread": "", "day": {"date": "", "tries": 0}, "first": {"night": "", "ids": [], "why": "", "made": "", "told": ""}}
    path = os.path.join(dj.LOG_DIR, STATE)
    os.makedirs(dj.LOG_DIR, exist_ok=True)
    with open(path + ".lock", "a") as turn:
        fcntl.flock(turn, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8") as fh:
                phones = json.load(fh)["phones"]
            mine = phones.setdefault(key, fresh)
            mine = phones[key] = {"made": str(mine["made"]), "unread": str(mine.get("unread") or ""), "day": {
                "date": str((mine.get("day") or {}).get("date") or ""), "tries": int((mine.get("day") or {}).get("tries") or 0)}, "first": {**fresh["first"], **{
                k: list(v) if k == "ids" else str(v) for k, v in (mine.get("first") or {}).items() if k in fresh["first"]}}, "brought": sorted(map(str, mine["brought"])), "rows": {i: {"waits": list(e["waits"]), "told": e["told"], "tries": [
                {k: t[k] for k in ("night", "nights", "campaign", "ok")} for t in e["tries"]], "long": int(e.get("long") or 0)} for i, e in mine["rows"].items()}}
        except FileNotFoundError:
            phones = {key: fresh}
            mine = fresh
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            if write:
                os.replace(path, path + ".unreadable")
            phones = {key: fresh}
            mine = fresh
        yield mine
        if not write:
            return
        phones = {k: {a: b for a, b in of.items() if a != "day" or b["date"]} for k, of in phones.items()}     # only where a block by day was made
        fd, tmp = tempfile.mkstemp(dir=dj.LOG_DIR, prefix=f".{STATE}.")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"schema": "repeat-moved.v1", "phones": phones}, fh, indent=1)
            fh.write("\n")
        os.replace(tmp, path)


def entry(mine, d):
    return mine["rows"].setdefault(d.id, {"waits": [], "told": "", "tries": [], "long": 0})


def open_ones(mine, dues, minutes=0):
    """(the due rows a sitting may take, {row id: why not}): not one whose repeat was made and whose records are not in the summary
    yet (its post is on hold), nor one that ended TRIES times without a number. One that was told to be longer than the phone's
    `minutes` (night) is in neither, until there are more."""
    free, closed = [], {}
    for d in dues:
        if minutes and mine["rows"].get(d.id, {}).get("long", 0) >= minutes:
            continue
        tries = [t for t in mine["rows"].get(d.id, {}).get("tries", []) if t["nights"] == d.nights]
        made = next((t for t in tries if t["ok"]), None)
        if made:
            closed[d.id] = f"measured in {made['campaign']}, its records are not on main yet"
        elif len(tries) >= TRIES:
            closed[d.id] = f"{TRIES} repeats ended without a number, " + ("no more are made" if d.wanted else "left to the weekly run")
        else:
            free.append(d)
    return free, closed


# ---------------------------------------------------------------- one sitting

def three_counted(dj, chosen):
    """The pairs of one list with the launches that leave changed.MIN_RUNS counted ones. The caches of a newer LiteRT-LM build leave the phone when a
    list ends (dashboard_job.drop_beside_caches), so in every list its first launch with a model file builds them and does not count. For a text task
    the runner makes one more by itself (run_cell.counts_second_pass), for the engine's own benchmark it does not: there
    the file's first pair gets a launch more, on both sides. Not where regime=warm on the GPU builds them in the first pass: on the CPU the summary
    leaves out the launch whose log says that it wrote the cache, a warm one too (build_summary.wrote_cache)."""
    beside, built, out = [n for n, d in enumerate(chosen) if d.old and "beside=" in d.new.split("#", 1)[0]], set(), list(chosen)
    for n, (_, c) in zip(beside, pair_cells([(chosen[n].old, chosen[n].new) for n in beside])):
        cache = (c["base_arm"], c["model_id"], c["opts"].get("file"), c["opts"]["beside"])
        in_first_pass = c["opts"].get("regime") == "warm" and c["opts"].get("backend") != "cpu"
        if c["runtime"] != "litert-lm" or in_first_pass or dj.phone_runner().counts_second_pass(c["runtime"], c["task"]) or cache in built:
            continue
        built.add(cache)
        if int(c["opts"].get("runs", RUNS)) <= changed.MIN_RUNS:
            out[n] = chosen[n]._replace(new=one_launch_more(chosen[n].new), old=one_launch_more(chosen[n].old))
    return out


def list_text(dj, schedule, dev, chosen):
    """The generated list: the session anchor row (the one that admits a session), then each pair, the lines byte for byte but for the launches that
    three_counted adds. On the night after the first one the new version's line stands before the pinned one's, on the third the other way round again."""
    chosen = three_counted(dj, chosen)
    with open(os.path.join(dj.ROOT, schedule["anchors"]), encoding="utf-8") as fh:
        text = fh.read().split("\n")
    anchors = [text[c["line"] - 1].rstrip("\r") for c in dj.anchor_cells(schedule, dev["platform"])[:1]]

    def cell(line):
        return (*regression_watch.cell_key_of(line), "beside=" in line.split("#", 1)[0], "regime=warm" in line.split("#", 1)[0])
    keys, take = [cell(ln) for ln in anchors], []
    for d in chosen:
        for line in [ln for ln in ((d.new, d.old) if d.nights % 2 else (d.old, d.new)) if ln]:
            if cell(line) in keys:
                anchors[keys.index(cell(line))] = line      # one file has a cell once: the pair's line is the anchor's too
            elif line not in take:
                take.append(line)
    head = ["# generated by scripts/repeat_moved.py: what a new version changed on one night, measured on another "
            "(docs/dashboard-recurring-job-v1.md, section 20); not a committed matrix"]
    head += [f"# night {d.nights + 1} of {d.id}: {d.why} ({d.file})" for d in chosen]
    if chosen and chosen[0].catalog:
        head.append(dj.EXTRA_CATALOG_HEADER + json.dumps(chosen[0].catalog))
    return "\n".join(head + anchors + take) + "\n", anchors + take


def longer_rests(dj, path):
    """The seconds the launches of a list rest beyond what their own rows ask for: the runner takes the longer rest of a row and
    the one before it (run_campaign.rest_before), and no log of another list has them in this order."""
    dj.phone_runner()       # its folder is on the path from then on
    import run_campaign
    anchors, payload, _ = run_campaign.parse_cells(path)
    before, more = run_campaign.own_rest(anchors[-1]) if anchors else 0, 0
    for _, _, _, c in run_campaign.payload_schedule(payload):
        more += run_campaign.rest_before(c, before)[0] - run_campaign.own_rest(c)
        before = run_campaign.own_rest(c)
    return more


def sitting_args(args, path, chosen, minutes, release_by=None):
    """The arguments of a repeat or a first night: a run of one cells file, as a retake is one."""
    named = LIST_RE.match(os.path.basename(path))
    return argparse.Namespace(**dict(
        vars(args), cells=path, suffix=named[1] if named else KIND, part=None, part_entry=None, week_left=None, rerun_files={}, skip_tonight=set(),
        profile=False, one_part=True, retake=None, comparison=None, release_by=release_by or getattr(args, "release_by", None),
        repeat={"ids": [d.id for d in chosen], "nights": [d.nights + 1 for d in chosen], "seconds": minutes * 60,
                "env": {"GATE_RETRY": "0"}}))


def seconds_of(dj, schedule, key, dev, args, chosen, minutes, folder, lengths):
    """(what a sitting over these rows takes as the job counts it, its trial list). `lengths`: hold_eta.history, read once."""
    path = os.path.join(folder, f"trial-{len(chosen)}-{chosen[-1].nights}-{abs(hash(chosen[-1].id))}.cells")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(list_text(dj, schedule, dev, chosen)[0])
    runs = dj.sitting_runs(schedule, dev, sitting_args(args, path, chosen, minutes), {})
    s = hold_eta.Sitting(hold_eta.plan_stages(runs, dev, key, lengths, platform_token=dj.PLATFORM_TOKEN[dev["platform"]]), lengths)
    return sum(dj.first_need(s, path)) + longer_rests(dj, path), path


def choose(dj, schedule, key, dev, args, dues, left, minutes, fits=lambda path: ""):
    """([Due] of one sitting that is over in `left` seconds and in `minutes`, its seconds, {row id: why not}): in the order of the
    queue, a row that does not fit leaves its time to the next one. `fits(trial list)`: why the phone cannot run it now, or ""."""
    room = minutes * 60 * PLANNED
    most = min(left, room)
    chosen, took, words, lengths = [], 0.0, {}, hold_eta.history(dj.LOG_DIR, key) if dues else {}
    with tempfile.TemporaryDirectory(prefix="repeat-") as folder:
        alone = None
        for d in dues:
            if chosen and d.catalog != chosen[0].catalog:
                words[d.id] = "another list of models: a night of its own"
                continue
            if chosen and alone and took + alone / 2 > most:
                words[d.id] = "no time left for it in this night's repeat"      # not even a pair half as long as the first
                continue
            need, path = seconds_of(dj, schedule, key, dev, args, chosen + [d], minutes, folder, lengths)
            if need > most:
                words[d.id] = (f"{TOO_LONG}: {need / 60:.0f} minutes by itself, a night's repeat has room for {room / 60:.0f}" if not chosen
                               and need > room else "no time left for it in this night's repeat" if chosen else
                               f"needs {need / 60:.0f} minutes, {max(left, 0) / 60:.0f} are left")
                continue
            why = fits(path)
            if why:
                words[d.id] = why
                continue
            alone = alone or need
            chosen, took = chosen + [d], need
    return chosen, took, words


def brought(dj, key):
    """The entries of the phone's models/ that came with a repeat and that no run of the week has needed since. Without repeats
    they would not be there, so any run may have their room first (dashboard_job.part_state, evening_next), with the switch
    off again too."""
    if not os.path.exists(os.path.join(dj.LOG_DIR, STATE)):
        return set()
    with state(dj, key, write=False) as mine:
        return set(mine["brought"])


def leftovers(dj, key, sizes, keep):
    """[entries of `sizes` (PhoneNow.sizes) that a repeat brought and nothing in `keep` names]."""
    names = brought(dj, key)
    return [n for n in sorted(sizes) if n in names and not dj.of_models(n, keep)]


def claimed(dj, key, names):
    """The evening's list for the week's runs of tonight: what it names is theirs from now on."""
    if brought(dj, key) & names:
        with state(dj, key) as mine:
            mine["brought"] = sorted(set(mine["brought"]) - names)


def write_list(dj, schedule, key, dev, date, chosen, kind=KIND):
    path = os.path.join(dj.LOG_DIR, f"{kind}-{date}-{key}.cells")
    os.makedirs(dj.LOG_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(list_text(dj, schedule, dev, chosen)[0])
    return os.path.relpath(path, dj.ROOT)


def not_held(left):
    """The one line about moved pins that are held against no night of the version before."""
    return (f"{len(left)} moved pin{'s' if len(left) > 1 else ''} not held against the version before; only a night with both side by side "
            f"can tell: {'; '.join(left[:3])}" + (f"; {len(left) - 3} more" if len(left) > 3 else ""))


def names(dues, most=4):
    return "; ".join(d.name for d in dues[:most]) + (f"; {len(dues) - most} more" if len(dues) > most else "")


def left_to(dues, words):
    """What is left to do for rows that repeats give up on: `words`, the weekly run's part, and what a pair of no weekly list has."""
    out = [words] if any(not d.wanted for d in dues) else []
    return ", ".join(out + (["a wanted pair of a new version waits for a later night while it is wanted"] if any(d.wanted for d in dues) else []))


def next_step(key):
    return f"; next: python3 scripts/repeat_moved.py plan --device {key}"


# ---------------------------------------------------------------- the evening and the night

def evening(dj, schedule, key, dev, args, start, runs, ask):
    """The repeat expected in the night that begins at `start`, as a run of the job whose files the evening step sends after the
    week's -> [(Part, seconds)], none when nothing is due, no time is left or the phone has no room for the files. `runs`: the
    night's (dashboard_job.night_runs); `ask(part)`: evening_next with this run after them -> (Send, words).
    A fault here leaves the evening as it was without repeats."""
    minutes = minutes_on(dj, dev)
    if not minutes or dev["platform"] != "android":
        return []
    try:
        deadline = dj.release_deadline(dev, start)
        dues = due(dj, schedule, key, dev, start)
        with state(dj, key, write=False) as mine:
            dues, _ = open_ones(mine, left_to_list(dj, schedule, key, dev, start, dues), minutes)
        if deadline is None or not dues or dj.behind():
            return []
        left = (deadline - start).total_seconds() - dj.night_seconds(runs, dj.night_plan(runs, dev, start)) - hold_eta.GATE_RESERVE_S

        def fits(path):
            send, words = ask(dj.Part(path, 0.0, KIND, dj.REPEAT))
            said = words.get(KIND, "")
            return "" if send is not None and send.part.cells == path or said.startswith("every copy on the phone") and "too little room" \
                not in said else said or "its files wait for another run's"
        chosen, took, words = choose(dj, schedule, key, dev, args, dues, left, minutes, fits)
        if not chosen:
            dj.log(f"repeat: {len(dues)} due, none expected tonight: {next(iter(words.values()))}")
            return []
        path = write_list(dj, schedule, key, dev, start.date().isoformat(), chosen)
        coming = {c.prefix for c, _ in dj.PhoneNow(dev).lacks(path) or []}
        with state(dj, key) as mine:
            mine["brought"] = sorted({*mine["brought"], *coming})
        dj.log(f"repeat: expected after the week's runs (~{hold_eta.fmt_span(took)}): "
               + "; ".join(f"{d.name} ({d.why})" for d in chosen) + (f"; {len(dues) - len(chosen)} more due" if len(dues) > len(chosen) else ""))
        return [(dj.Part(path, 0.0, KIND, dj.REPEAT), took + hold_eta.GATE_RESERVE_S)]
    except Exception as e:  # noqa: BLE001 — a repeat never costs the week its evening
        dj.log(f"repeat: none tonight: {type(e).__name__}: {e}")
        return []


def first_evening(dj, schedule, key, dev, args, start, runs, ask, can=None):
    """The first night's sitting of the night that begins at `start`, as a run of the job whose files the evening step sends before the
    week's -> [(Part, seconds)]: the pairs of a new version that no night has measured and that no list has which still runs tonight
    beside it. None with the switch off, when nothing is due, or when the phone has no room. `runs`: the week's (dashboard_job.night_runs);
    `ask(part, seconds)`: evening_next with this run before them -> (Send, words); `can`: own_night's. What it chose, or why nothing,
    stands in the state: the night makes that list and no other. A fault here leaves the evening as it was without it."""
    minutes = minutes_on(dj, dev, FIRST_KEY)
    if not minutes or dev["platform"] != "android":
        return []
    chosen, took, why, date = [], 0.0, "", start.date().isoformat()
    try:
        deadline = dj.release_deadline(dev, start)
        if deadline is None or dj.behind():
            return []

        def beside(seconds):
            """The lists that still run tonight after a sitting of so many seconds."""
            return {p.cells for p in dj.night_plan([(dj.Part("", 0.0, FIRST, dj.FIRST), seconds), *runs], dev, start) if p.cells}

        def fits(path):
            send, words = ask(dj.Part(path, 0.0, FIRST, dj.FIRST), minutes * 60 * PLANNED)
            said = words.get(FIRST, "")
            return "" if send is not None and send.part.cells == path or said.startswith("every copy on the phone") and "too little room" \
                not in said else said or "its files wait for another run's"
        lists = beside(minutes * 60 * PLANNED + hold_eta.GATE_RESERVE_S)
        while True:
            pairs = first_pairs(dj, schedule, key, dev, start, lists)[0]
            dues = own_night(dj, schedule, key, dev, start, pairs, can) if pairs else []
            with state(dj, key, write=False) as mine:
                dues, closed = open_ones(mine, dues, minutes)
            if not dues:
                chosen, why = [], next(iter(closed.values()), "")
                if not why and pairs:
                    why = "the week's order gives this night to its lists"
                if not why and lists and first_pairs(dj, schedule, key, dev, start)[0]:
                    why = "tonight's lists have the lines that are due"
                break
            chosen, took, words = choose(dj, schedule, key, dev, args, dues, (deadline - start).total_seconds() - hold_eta.GATE_RESERVE_S, minutes, fits)
            why = "" if chosen else next(iter(words.values()))
            # a sitting shorter than its minutes can leave the time for one list more, which then brings its lines itself
            more = beside(took + hold_eta.GATE_RESERVE_S) - lists if chosen else set()
            if not any(d.file in more for d in chosen):
                break
            lists |= more
        out = []
        if chosen:
            path = write_list(dj, schedule, key, dev, date, chosen, FIRST)
            coming = {c.prefix for c, _ in dj.PhoneNow(dev).lacks(path) or []}
            with state(dj, key) as mine:
                mine["brought"] = sorted({*mine["brought"], *coming})
            out = [(dj.Part(path, 0.0, FIRST, dj.FIRST), took + hold_eta.GATE_RESERVE_S)]
            dj.log(f"{FIRST_WORDS}: expected before the week's runs (~{hold_eta.fmt_span(took)}): " + "; ".join(d.name for d in chosen)
                   + (f"; {len(dues) - len(chosen)} more on another night or with their lists" if len(dues) > len(chosen) else ""))
        elif why:
            dj.log(f"{FIRST_WORDS}: {len(dues)} due, none expected tonight: {why}")
    except Exception as e:  # noqa: BLE001 — it never costs the week its evening
        chosen, out, why = [], [], f"stopped in the evening: {type(e).__name__}: {dj.one_line(e)}"
        dj.log(f"{FIRST_WORDS}: none tonight: {why}")
    with state(dj, key) as mine:
        mine["first"].update(night=date, ids=[d.id for d in chosen], why=why)
    return out


def retake_waits(dj, key):
    return bool(regression_watch.pending_counts(dj.LOG_DIR, root=dj.ROOT).get(key))


def week_open(dj, schedule, key, dev, now):
    """Whether the week still lacks a run or a retake of the phone waits: its next firing is theirs."""
    if retake_waits(dj, key):
        return True
    sessions = dj.device_sessions({"devices": {key: dev}}, dj.load_rows(), dj.load_admission(),
                                  regression_watch.retake_sitting_dirs(dj.ROOT))[key]
    return not dj.week_state(schedule, dev, sessions, dj.load_session_cells(), dj.week_start(now.astimezone()),
                             dj.load_session_gate())[0]


def firing(dj, schedule, largs, over, first=False):
    """The repeat of a phone's own firing, after its week (dashboard_job.own_firing), or, `first`, the pairs of a first night, before it.
    `over`: the week needs no more of this
    night. One ledger line when something was due (device column repeat-<phone>), whether it ran or not. No fault here
    reaches the firing, and nothing here changes its exit code. -> whether other runs may follow in this night: not after a
    repeat that ended badly, nor on a phone that is not ready."""
    minutes = minutes_on(dj, schedule["devices"][largs.only], FIRST_KEY if first else SWITCH_KEY)
    if not minutes or schedule["devices"][largs.only]["platform"] != "android":
        return True     # only there can a second version run beside the pinned one, and be sent by the evening step
    key, t0, started = largs.only, time.time(), dj.datetime.datetime.now()
    row = {"started": f"{started:%F %T}", "device": f"{KIND}-{key}", "campaign": "", "attempt": 1}
    try:
        code, words, camp = night(dj, schedule, key, schedule["devices"][key], largs, over, started, minutes, first)
    except Exception as e:  # noqa: BLE001 — see above
        code, words, camp = dj.EXIT_CONFIG, f"stopped: {type(e).__name__}: {dj.one_line(e)}{next_step(key)}", ""
    dj.log(f"{FIRST_WORDS if first else 'repeat'}: {words}")
    if words != NONE_DUE:
        dj.ledger(dict(row, ended=f"{dj.datetime.datetime.now():%F %T}", campaign=camp, exit=code, reason=dj.one_line(words, 1500),
                       verdict=dj.VERDICT_NAME.get(code, str(code)) if camp or code != dj.EXIT_OK else dj.NOTHING,
                       minutes=round((time.time() - t0) / 60, 1)))
    return code == dj.EXIT_OK


NONE_DUE = "nothing due"


def tonights(dj, schedule, key, dev, now, evening):
    """([Due] of a first night, {release: (its lines on the phone, those measured)}, why there are none): those the evening chose (its
    part of the state). Without an evening for this night, those whose lists the week has already run: the others' lists still come."""
    if evening["night"] == now.date().isoformat():
        dues, of = first_pairs(dj, schedule, key, dev, now)
        return [d for d in dues if d.id in evening["ids"]], of, "" if evening["ids"] else evening["why"]
    dues, of = first_pairs(dj, schedule, key, dev, now, set(dj.week_files(schedule, key, dev, now)[1]))
    return own_night(dj, schedule, key, dev, now, dues), of, ""


def night_of_version(of, measured):
    """What a first night's ledger line begins with: "b13656: first night, 5 of 22 pairs measured". `measured`: tonight's."""
    out = []
    for release, (lines, had) in of.items():
        mine = sum(d.release == release for d in measured)
        if had < lines:
            out.append(f"{release}: {FIRST_WORDS}, {had + mine} of {lines} pairs measured" + (f", {mine} of them tonight" if had and mine else "")
                       + (f"; the other {lines - had - mine} on the next nights or with their lists" if had + mine < lines else ""))
    return "; ".join(out)


def night(dj, schedule, key, dev, args, over, now, minutes, first=False):
    """(exit code, words, campaign) of firing()."""
    left, bad, unread, date, of = [], [], "", now.date().isoformat(), {}
    if first:
        with state(dj, key, write=False) as mine:
            chose = dict(mine["first"])
        if date in (chose["made"], chose["told"]):
            return dj.EXIT_OK, NONE_DUE, ""
        dues, of, why = tonights(dj, schedule, key, dev, now, chose)
        if why:
            with state(dj, key) as mine:
                mine["first"]["told"] = date
            return dj.EXIT_OK, f"{night_of_version(of, [])}; no sitting: {why}", ""
    else:
        dues = left_to_list(dj, schedule, key, dev, now, due(dj, schedule, key, dev, now, left=left, bad=bad))
    if left:
        dj.log(f"repeat: {not_held(left)}")
    if bad:
        with state(dj, key) as mine:        # once a night, so that the morning check has it until somebody repairs it
            unread = "" if mine["unread"] == date else f"; left out: {'; '.join(bad[:3])}" + (f"; {len(bad) - 3} more" if len(bad) > 3 else "")
            mine["unread"] = date
    if not dues:
        return dj.EXIT_OK, NONE_DUE + unread, ""
    with state(dj, key) as mine:
        for gone in {i for i in mine["rows"] if i.endswith(" first") == first} - {d.id for d in dues}:      # measured since, or its line has left the list
            del mine["rows"][gone]
        free, closed = open_ones(mine, dues, minutes)
        done_tonight = not first and mine["made"] == date
    if not free and not closed:
        return dj.EXIT_OK, NONE_DUE + unread, ""
    chosen, why, camp, code, took = [], "", "", dj.EXIT_OK, 0.0
    if not free:
        return dj.EXIT_OK, f"nothing run: {len(closed)} due, all of them " + next(iter(closed.values())) + unread, ""
    deadline = dj.release_deadline(dev, getattr(args, "started_at", None) or now, getattr(args, "release_by", None))
    words = {}
    if done_tonight:
        why = "tonight's repeat has been made"
    elif dj.behind():
        why = f"the checkout stayed behind origin/main, where the lists may have changed: {dj.behind()}"
    elif not over:
        why = "the week's part of this firing did not end well"
    elif deadline is None:
        why = "the phone has no release_by, so no time is free"
    else:
        late = dj.outside_window(dev, now) or (dj.late_firing(schedule, key, dev, now.astimezone(), key)
                                               if getattr(args, "release_by", None) is None else "")
        nxt = dj.next_firing(dj.slot_times(schedule, key), now.astimezone())
        nxt = nxt.replace(tzinfo=None) if nxt is not None else None
        if nxt is None or nxt >= deadline:
            if first and retake_waits(dj, key):     # it runs behind the first night, and no firing is left that would bring it
                late = late or "a retake waits, and tonight has no later firing for it"
        elif week_open(dj, schedule, key, dev, now):
            deadline = nxt - datetime.timedelta(seconds=hold_eta.GATE_RESERVE_S)     # that firing is the week's
        left = (deadline - now).total_seconds() - hold_eta.GATE_RESERVE_S
        if late:
            why = late
        elif dj.android_state(dev["serial"]) != "device":
            why, code = "the phone is not ready; the next firing asks again", dj.EXIT_DEVICE
        else:
            dj.use_adb_server(dev["serial"], key)
            phone, before = dj.PhoneNow(dev), {"beside_out": dj.beside_out_before(key), "beside_used": dj.beside_used(key)}

            def fits(path):
                info = {}
                dj.note_builds(info, dj.android_side_builds_missing(dev["serial"], [path], dev=dev), dev)
                largs = argparse.Namespace(**dict(vars(sitting_args(args, path, free[:1], minutes)), **before))
                st = dj.part_state(schedule, key, dev, largs, info, dj.Part(path, 0.0, KIND, dj.REPEAT), phone=phone, now=now)
                return "" if st.word == dj.RUNS else st.why
            chosen, took, words = choose(dj, schedule, key, dev, args, free, left, minutes, fits)
            why = "" if chosen else next((w for w in words.values() if not w.startswith(TOO_LONG)), "")
    ran = began = ok = False
    gave = {}
    if chosen:
        # a try counts from its start, so that one that is killed counts too, and a fault that stays does not take the phone at every firing
        with state(dj, key) as mine:
            for d in chosen:
                entry(mine, d)["tries"].append({"night": date, "nights": d.nights, "campaign": "", "ok": False})
        code, reason, camp, began, ran, ok, gave = sit(dj, schedule, key, dev, args, chosen, minutes, date, f"{deadline:%H:%M}", FIRST if first else KIND)
        why = reason
    told, failed, long = [], [], [d for d in free if words.get(d.id, "").startswith(TOO_LONG)]
    with state(dj, key) as mine:
        if camp and ran:
            (mine["first"] if first else mine)["made"] = date
        for d in long:
            entry(mine, d)["long"] = minutes
        for d in free:
            e = entry(mine, d)
            if d in chosen:
                started = e["tries"].pop()
            if d in chosen and began and d.id not in gave:
                e["waits"] = [n for n in e["waits"] if n != date]
                e["tries"].append(dict(started, campaign=camp, ok=ok))
                if not ok and sum(t["nights"] == d.nights for t in e["tries"]) >= TRIES:
                    failed.append(d)
            elif not first and not done_tonight and date not in e["waits"]:
                e["waits"].append(date)
                if len(e["waits"]) >= WAIT_NIGHTS and not e["told"]:
                    e["told"] = date
                    told.append(d)
    if first:
        text = night_of_version(of, chosen if ok else []) + (f"; no sitting: {why}" if not began else ("" if ok else "; tonight's were not measured whole")
                                                             + f": {names(chosen, len(chosen))}: {reason}")
    elif camp and ran:
        text = (f"measured{' again' if any(d.nights for d in chosen) else ''}, {len(chosen)} row{'s' if len(chosen) > 1 else ''}: "
                + "; ".join(f"{d.name} (night {d.nights + 1})" for d in chosen) + f": {reason}"
                + (f"; {len(free) - len(chosen)} more wait" if len(free) > len(chosen) else ""))
    elif began:
        text = f"started and not measured, {len(chosen)} row{'s' if len(chosen) > 1 else ''}: {names(chosen)}: {reason}"
    else:
        text = f"nothing run, {len(free)} due ({names(free, 2)})" + (f": {why}" if why else "")
    if gave:
        text += f"; {len(gave)} of them stopped without a fault of theirs and wait: {'; '.join(dict.fromkeys(gave.values()))}"
    if long:
        text += (f"; {'; '.join(f'{d.name} {words[d.id]}' for d in long[:4])}" + (f"; {len(long) - 4} more" if len(long) > 4 else "")
                 + f": no repeat of {'it' if len(long) == 1 else 'them'} is made" + (", left to the weekly run" if not all(d.wanted for d in long) else "") + next_step(key))
    if told:
        text += f"; no room on {WAIT_NIGHTS} nights, {left_to(told, 'left to the weekly run if none comes')}: {names(told)}{next_step(key)}"
    if failed:
        text += (f"; ended {TRIES} times without a number, " + ("no more are made" if all(d.wanted for d in failed) else "left to the weekly run")
                 + f": {names(failed)}{next_step(key)}")
    return code, text + unread, camp


def folders(dj):
    """The repeats' folders among the results: a new one says that a repeat had the phone."""
    raw = os.path.join(dj.ROOT, "results", "raw")
    return {name for name in (os.listdir(raw) if os.path.isdir(raw) else ()) if is_campaign(name)}


def gave_way(dj, sitting, chosen):
    """{row id: why} of the pairs whose new line a sitting left out for nothing the new version did there (beside_guard.NO_TRY), above
    all the time a night has for new versions: that was no try of theirs, and they wait as if it had not begun with them."""
    out = {}
    for d in sitting:
        for said in filter(None, map(beside_guard.read_line, (dj.read_session_json(d) or {}).get("skipped") or ())):
            if said["cause"] in beside_guard.NO_TRY:
                for x in chosen:
                    ((_, c),) = pair_cells([(x.old, x.new)])
                    if (c["arm"].split()[0], c["model_id"], c["task"], c["opts"]["beside"]) == (said["arm"], said["model"], said["task"], said["beside"]):
                        out[x.id] = beside_guard.cause_words(said)
    return out


def sit(dj, schedule, key, dev, args, chosen, minutes, date, release_by, kind=KIND, list_key=None):
    """One repeat: attempt() of the job on its list, its post left for the firing's end -> (exit code, reason, campaign, whether it began: not when
    the phone was never taken, whether its run was made, whether every row of it has its records in an admitted session, gave_way())."""
    path = write_list(dj, schedule, list_key or key, dev, date, chosen, kind)
    rargs, camp, sitting = sitting_args(args, path, chosen, minutes, release_by), "", []
    other = dj.device_lock(key)
    if other:
        return dj.EXIT_BUSY, f"a sitting is running on it (pid {other})", "", False, False, False, {}
    dj.open_log(key)
    try:
        dj.log(f"=== {WORDS[kind]}: {len(chosen)} due over {path}: " + "; ".join(f"{d.name} ({d.why})" for d in chosen))
        before, there, began = set(dj.PhoneNow(dev).sizes), folders(dj), True
        try:
            code, reason, camp, sitting = dj.attempt(schedule, key, dev, 1, rargs)
        except (dj.NoRoom, dj.TooLate, dj.Busy) as e:
            code, reason, began = dj.EXIT_BUSY, str(e), folders(dj) != there
        except (dj.FloorShort, dj.NotReady) as e:
            code, reason, began = dj.EXIT_DEVICE, str(e), folders(dj) != there
        except dj.ConfigError as e:
            code, reason = dj.EXIT_CONFIG, str(e)
        except Exception as e:  # noqa: BLE001 — a try like any other: the next one is the last
            code, reason = dj.EXIT_CONFIG, f"stopped: {type(e).__name__}: {dj.one_line(e)}"
        caches = set(dj.PhoneNow(dev).sizes) - before if before else set()
        if caches:
            with state(dj, key) as mine:
                mine["brought"] = sorted({*mine["brought"], *caches})
        dj.log(f"=== {WORDS[kind]} done: {dj.VERDICT_NAME.get(code, code)} ({reason}) exit {code}")
        # as a retake is counted: 0 only when its run was made and every row of it has a record
        judged, reason = dj.retake_result(code, reason, [dj.read_session_json(d) for d in sitting])
        ran = bool(dj.payload_dirs(sitting))
        dj.leave_post(key, dev, rargs, code, sitting)
        dj.after_phone(more=True)       # what follows in this night does not wait for it (own_firing makes the last of it)
        return judged if judged != dj.EXIT_OK else code, reason, camp or "", began, ran, judged == dj.EXIT_OK, gave_way(dj, sitting, chosen)
    finally:
        dj._unlock(f".job.lock.{key}")
        dj.open_log("auto")


# ---------------------------------------------------------------- the day a version's lines came

def landed(dj, day):
    """The newer releases whose lines came into the lists on `day` (release_road.landed_on). None with the switch off, nor when this
    computer's notes cannot be read: the log says that, and the night has them."""
    try:
        import release_road
        return release_road.landed_on(dj.ROOT, day) if minutes_on(dj, what=DAY_KEY) else set()
    except Exception as e:  # noqa: BLE001 — the phone's firing goes on without them
        dj.log(f"WARN {DAY_WORDS}: which releases came cannot be read: {type(e).__name__}: {dj.one_line(e)}")
        return set()


def booked(dj, key, now):
    """(why the bookings of the phone keep it from being taken at `now`, or "", when the next one of that day begins, or None).
    The program that LOCAL_PATHS names as "phone_bookings" is asked for the phone and the day: its first line is these two words, then one
    line a booking, "09:15 12:15". No such answer keeps the phone too."""
    program, asked = dj.local_path("phone_bookings"), [key, f"{now:%F}"]
    if not program:
        return 'no program of this computer says who has booked the phone ("phone_bookings" in ops/local-paths.json)', None
    try:
        p = subprocess.run([program, *asked], capture_output=True, text=True, timeout=60)
        head, *spans = [ln.split() for ln in p.stdout.splitlines()] or [[]]
        if p.returncode or head != asked or any(len(s) != 2 or not all(map(TIME_RE.fullmatch, s)) or s[0] >= s[1] for s in spans):
            raise ValueError(f"exit {p.returncode}: {dj.one_line(p.stderr or p.stdout, 200)}")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return f"the bookings of the phone cannot be read: {type(e).__name__}: {dj.one_line(e, 240)}", None
    clock = f"{now:%H:%M}"
    following = min((a for a, _ in spans if a > clock), default="")
    return (next((f"it is booked from {a} to {b}" for a, b in sorted(spans) if a <= clock < b), ""),
            now.replace(hour=int(following[:2]), minute=int(following[3:]), second=0, microsecond=0) if following else None)


def day(dj, schedule, args, now, until):
    """The look of a phone's firing by day in the hours that wait for a newer release, open till `until` (docs §20): on the day its lines came
    its pairs that no night has measured (first_pairs) are measured in one block, DAY_TRIES times at most. -> the exit code, None when nothing
    of it waits: then nothing is said."""
    key, dev, date, t0, camp = args.only, schedule["devices"][args.only], now.date().isoformat(), time.time(), ""
    came, minutes = landed(dj, now.date()), minutes_on(dj, schedule["devices"][args.only], DAY_KEY)
    if not came or not minutes:
        return None
    try:
        with state(dj, key, write=False) as mine:
            tries = mine["day"]["tries"] if mine["day"]["date"] == date else 0
        if tries and not args.dry_run:      # what a block of today measured goes out as soon as this computer measures nothing itself
            dj.take_owed(key, dev, args)
            dj.after_phone(more=True)
            now = max(now, dj.datetime.datetime.now())      # a post can take most of an hour
        dues = [d for d in first_pairs(dj, schedule, key, dev, now, by_day=True)[0] if release_of(d.release) in came] if tries < DAY_TRIES else []
        if not dues:
            return None
        code, words, camp = block(dj, schedule, key, dev, args, dues, now, until, minutes, tries)
    except Exception as e:  # noqa: BLE001 — a fault here ends this firing with its line; the night asks for the same pairs
        code, words = dj.EXIT_CONFIG, f"stopped: {type(e).__name__}: {dj.one_line(e)}"
    dj.log(f"{DAY_WORDS}: {words}")
    if not args.dry_run:
        dj.ledger({"started": f"{now:%F %T}", "ended": f"{dj.datetime.datetime.now():%F %T}", "device": f"{KIND}-{key}", "campaign": camp, "exit": code,
                   "verdict": dj.VERDICT_NAME.get(code, str(code)) if camp or code != dj.EXIT_OK else dj.NOTHING, "attempt": 1,
                   "reason": f"{DAY_WORDS}: {dj.one_line(words, 1500)}", "minutes": round((time.time() - t0) / 60, 1)})
    return code


def done_with(dj, schedule, key, dev, args, now):
    """The models (dj.android_models_of) of the lists that this phone has done this week and that nothing still to run needs: no list, no row
    left open, no pending retake. The evening takes them off the phone when it needs their room, so a block by day may do it before."""
    at, weekly = now.astimezone(), dj.weekly_files(schedule, dev)
    known = dict(rows=dj.load_rows(), admitted=dj.load_admission(), skip=dj.regression_watch.retake_sitting_dirs(dj.ROOT),
                 session_cells=dj.load_session_cells(), session_gate=dj.load_session_gate())
    week = argparse.Namespace(**dict(vars(args), cells=None, part_entry=None, one_part=True, skip_tonight=set()))
    left = dj.sitting_left(schedule, key, dev, week, now=at, **known)
    done = dj.week_done(schedule, dev, left)
    if left is None:        # nothing of the week yet, or all of it
        sessions = dj.device_sessions({"devices": {key: dev}}, known["rows"], known["admitted"], known["skip"])[key]
        done = weekly if dj.week_state(schedule, dev, sessions, known["session_cells"], dj.week_start(at), known["session_gate"])[0] else set()
    token, texts = dj.PLATFORM_TOKEN[dev["platform"]], []
    for catalog, _, rows, *_ in dj.rerun_sets(key, dev, left, date=now.date().isoformat()):
        texts.append((catalog, dj.rerun_rows_text(schedule, dev, rows)))
    for catalog, entries in dj.retake_groups(key, dev, write=False, builds=False).items():
        texts.append((catalog, dj.regression_watch.retake_cells_text(dj.ROOT, schedule["anchors"], token, entries)[0]))
    with tempfile.TemporaryDirectory(prefix="again-") as folder:
        again = {os.path.join(folder, f"{i}.cells") for i in range(len(texts))}
        for path, (catalog, text) in zip(sorted(again, key=lambda p: int(os.path.basename(p)[:-6])), texts):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text + (dj.EXTRA_CATALOG_HEADER + json.dumps(catalog) + "\n" if catalog else ""))
        return dj.models_of(done, dev) - dj.models_of((weekly - done) | again, dev)


def block(dj, schedule, key, dev, args, dues, now, until, minutes, tries):
    """(exit code, words, campaign) of day(). While a timing run uses this computer nothing is sent: a block that has something to send waits
    for the end of it, the phone free for everybody meanwhile, and looks at all of it again. The wait ends before the phone's next look by
    day, which asks by itself: launchd starts none beside one that still runs."""
    run, last = dj.adb_throttle.TimingRun(dj.timing_run_file()), before_next_look(dj, schedule, key, now, until)
    while True:
        code, words, camp, again = block_now(dj, schedule, key, dev, args, dues, now, until, minutes, tries, run, last)
        if not again or args.dry_run:
            return code, words, camp
        if run.on():
            dj.log(f"{DAY_WORDS}: {TIMING}; waiting for its end, until {last:%H:%M} at the latest")
        while run.on() and dj.datetime.datetime.now() < last:
            dj.time.sleep(5)
        now = max(now, dj.datetime.datetime.now())
        if now >= last:
            return code, words, camp


def before_next_look(dj, schedule, key, now, until):
    """Two minutes before the phone's next look by day (day_hours), `until` at the latest."""
    looks = [now.replace(hour=int(t[:2]), minute=int(t[3:]), second=0, microsecond=0)
             for w in dj.day_hours(schedule).get(key, []) if dj.DAYS[now.weekday()] in w["days"] for t in w["at"]]
    return min([until] + [t - DAY_STALE for t in looks if t > now])


def block_now(dj, schedule, key, dev, args, dues, now, until, minutes, tries, run, last):
    """One look of block(): its three answers, and whether to look again when no timing run (`run`) uses this computer, which is until `last`.
    Everybody else goes first, and a block that has begun is not given back: so it begins only when the phone is free, and takes no more
    pairs than are over before the hours are and before the next booking of the phone."""
    date, timing = now.date().isoformat(), run.on()

    def none(why, again=False):
        return dj.EXIT_OK, f"nothing run, {len(dues)} due ({names(dues, 2)}): {why}", "", again
    taken, back = booked(dj, key, now)
    end = min([now + datetime.timedelta(minutes=minutes), until] + ([back - DAY_SPARE] if back else []))
    why = dj.behind() or taken or (dj.android_state(dev["serial"]) != "device" and "the phone is not ready")
    if not why:
        try:
            dj.check_holds(dev, False)
        except dj.Busy:
            why = "another program has the phone or waits for it"
    if why:
        return none(why)
    dj.use_adb_server(dev["serial"], key)
    # a build is fetched when nothing is timed here
    phone, builds, sends = dj.PhoneNow(dev), dj.NightBuilds(args.dry_run or timing, min(end, last), dj.beside_out_before(key)), 0.0
    left_out = {"beside_out": dj.beside_out_before(key), "beside_used": dj.beside_used(key)}
    args = argparse.Namespace(**dict(vars(args), done_with=done_with(dj, schedule, key, dev, args, now)))

    def lacks(path):
        return builds.lacks(phone, path)[0], dj.push_need(phone.lacks(path))[0] or 0.0

    def room(path):
        largs = argparse.Namespace(**dict(vars(sitting_args(args, path, dues[:1], minutes)), **left_out))
        return dj.part_state(schedule, key, dev, largs, {}, dj.Part(path, 0.0, KIND, dj.REPEAT), phone=phone, now=now)

    def fits(path):
        if timing and any(lacks(path)):
            return TIMING
        # a pair that has no room on the phone leaves its place to the next one, and a small block runs where a large one has none
        st = room(path)
        return builds.pairs_lost(path, dev) or (st.why if st.word in (dj.NO_SPACE, dj.UNDER_FLOOR) else "")
    # each block of a day has a list of its own: the job reckons a list from its last run, and the block before had other rows
    named = f"{key}-{tries + 1}" if tries else key
    while True:     # the files go in the same minutes
        chosen, _, words = choose(dj, schedule, key, dev, args, dues, (end - now).total_seconds() - hold_eta.GATE_RESERVE_S - sends, minutes, fits)
        if not chosen:
            waits = TIMING in words.values()
            return none(TIMING if waits else next(iter(words.values())), waits)
        path = write_list(dj, schedule, named, dev, date, chosen, DAY)
        phone.forget(path)      # the same name with other rows
        (copies, gb), had = lacks(path), sends
        sends = gb * 1e9 / dj.send_pace(key)
        if sends <= had or not gb:
            break
    goes = {n: phone.sizes[n] for n in room(path).drops}
    if dj.datetime.datetime.now() - now > DAY_STALE and any(c.said.startswith("fetched: ") for c in builds.copies.values()):
        return none("the fetch of a build took too long", True)
    if not args.dry_run and (copies or gb) and run.on():       # one began meanwhile
        return none(TIMING, True)
    if args.dry_run:
        return dj.EXIT_OK, (f"would measure {names(chosen, len(chosen))} until {end:%H:%M} at the latest"
                            + (f", {sum(goes.values()):.1f} GB of copies that the week is done with go first" if goes else "")), "", False
    why = send_builds(dj, schedule, key, dev, copies, end, goes)
    if why:
        return none(why)
    with state(dj, key) as mine:        # a try counts from its start, so that one that is killed counts too
        mine["day"] = {"date": date, "tries": tries + 1}
    code, reason, camp, began, _, ok, _ = sit(dj, schedule, key, dev, argparse.Namespace(**dict(vars(args), line=False)), chosen, minutes, date, f"{end:%H:%M}", DAY, named)
    if not began:
        with state(dj, key) as mine:
            mine["day"] = {"date": date, "tries": tries}
        return none(reason)
    return code, f"{'measured' if ok else 'started and not measured whole'}, {len(chosen)} of {len(dues)} due: {names(chosen, len(chosen))}: {reason}", camp, False


def send_builds(dj, schedule, key, dev, copies, end, goes=None):
    """Send the builds that a block's lines launch and the phone lacks -> why one did not go, or "". The runner sends the model files itself.
    What makes the block's room (`goes`: {entry of models/: GB}) leaves the phone before the first of them; without a build to send the run
    takes it off itself, as any other."""
    if not copies:
        return ""
    other, hold = dj.device_lock(key), None
    if other:
        return f"a sitting is running on it (pid {other})"
    try:
        hold = dj.hold_acquire(schedule, dev)
        if goes:
            dj.android_drop(dev["serial"], goes, False)
        for c in copies:
            done, text = dj.send_one(hold, dev, dj.Send(None, c, c.bytes / 1e9, 0.0, end), end)[:2] if c.local else (False, c.said)
            if not done:
                return f"{dj.copy_name(c)} not sent ({text})"
        return ""
    except dj.Busy:
        return "another program took the phone"
    finally:
        dj.hold_release(hold)
        dj._unlock(f".job.lock.{key}")


# ---------------------------------------------------------------- by hand

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("plan",))
    ap.add_argument("--device", metavar="KEY", help="one phone (default: every Android phone with a firing of its own)")
    ap.add_argument("--at", metavar="TIME", help='the start of the night asked about, "YYYY-MM-DD HH:MM" (default: now)')
    ap.add_argument("--minutes", type=int, metavar="N", help=f"as if the switch {SWITCH_KEY} were N")
    args = ap.parse_args(argv)
    import dashboard_job as dj
    with open(dj.SCHEDULE, encoding="utf-8") as fh:
        schedule = json.load(fh)
    dj.register_devices(schedule)
    phones = [k for k, dev in schedule["devices"].items() if dev["platform"] == "android" and dj.slot_times(schedule, k)]
    if args.device and args.device not in phones:
        ap.error(f"--device: {args.device!r} has no Android phone with a firing of its own; the phones: {', '.join(phones)}")
    at = datetime.datetime.strptime(args.at, "%Y-%m-%d %H:%M") if args.at else datetime.datetime.now()
    schedule = dj.schedule_at(schedule, at)
    on = minutes_on(dj)
    print(f"switch {SWITCH_KEY}: {on}{'' if on else ', off: nothing below is run'}" + (f"; asked as if it were {args.minutes}" if args.minutes else ""))
    rows, admitted = dj.load_rows(), dj.load_admission()
    look = argparse.Namespace(only=None, release_by=None, line=True)
    for key in [args.device] if args.device else phones:
        dev = schedule["devices"][key]
        left, bad, minutes = [], [], args.minutes or minutes_on(dj, dev)
        dues = due(dj, schedule, key, dev, at, rows, admitted, left=left, bad=bad)
        with state(dj, key, write=False) as mine:
            free, closed = open_ones(mine, dues, minutes)
            closed.update({d.id: f"{TOO_LONG}, so no repeat is made" for d in dues if d not in free and d.id not in closed})
            waits = {i: len(e["waits"]) for i, e in mine["rows"].items()}
        chosen, took, _ = choose(dj, schedule, key, dev, look, free, minutes * 60, minutes) if free and minutes else ([], 0.0, {})
        print(f"{key}: {len(dues)} due" + (f"; a night would take {len(chosen)} in {took / 60:.0f} minutes, at most {minutes}" if dues and minutes else ""))
        for line in ([not_held(left)] if left else []) + bad:
            print(f"  {line}")
        pairs, of = first_pairs(dj, schedule, key, dev, at, set(dj.week_files(schedule, key, dev, at)[1]), rows, admitted)
        if any(had < lines for lines, had in of.values()):
            first, go = minutes_on(dj, dev, FIRST_KEY), [d.id for d in own_night(dj, schedule, key, dev, at, pairs)]
            print(f"  {night_of_version(of, [])}; due by itself, of the lists that have run this week: {len(pairs)}"
                  + ("" if first else f" (switch {FIRST_KEY}: 0, off)"))
            for d in pairs:
                print(f"    {d.name}: {d.why}" + ("" if d.id in go else "; not in this night, which the week's order gives to its lists"))
        for d in dues:
            print(f"  {'*' if d in chosen else ' '} night {d.nights + 1}: {d.name}: {d.why}"
                  + (f"; {waits[d.id]} night{'s' if waits[d.id] > 1 else ''} without room" if waits.get(d.id) else "")
                  + (f"; {closed[d.id]}" if d.id in closed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
