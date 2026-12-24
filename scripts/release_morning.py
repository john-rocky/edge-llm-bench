"""release_morning — a machine of its own (scripts/windows_week.py, scripts/linux_week.py) measures a new release on the next free
morning instead of waiting for its weekday (docs/dashboard-recurring-job-v1.md section 23).

The switch is devices.<key>.release_mornings.on of ops/dashboard-v1/schedule.json. With it on, scripts/dashboard_plists.py
renders one launchd agent more for the machine, which runs `./bench dashboard-job auto --only <key> --release-morning` on the
weekdays without a slot of the machine, at the hour of its slots (dashboard_job.release_mornings).

A release is due when a list of the machine names it, as its pin or as a beside= row, and has a program on record for
it, and no admitted list measured it. It gets one morning; what that morning leaves out, the machine's next
weekday slot measures. An engine gets one morning a week: its next release of that week waits for the weekday. A list
that was never measured, or whose releases are not known, waits for its weekday too.

A change that one session shows is decided by a second one (changed.py), and the weekday's next list would be that a week later. So a
release whose first session moved a row, or cannot judge one, gets one morning more: the rows the phones' rule calls due
(repeat_moved.due: 3 percent or more in either direction, at least changed.NEW_NIGHT hours before), each with the pinned rows of
its model and task on every engine (again_rows). SESSION.json names such a list's releases under release_again; it is no list
of the week.

The machine may be in use for other work. A morning begins only when nobody holds the machine at its start and no hours
until its end are booked, and it is tried on MORNINGS mornings. Its own hours are entered, by the command "book", in the timetable
that this machine has, as soon as a release waits for them, and taken out again when the morning is over or measured nothing (free). What stops one never counts as a failure of the week.
In one week a machine is taken on TAKEN release mornings at most, whatever came of them.
"""
import datetime
import json
import os
from pathlib import Path
import re
import sys

import dashboard_job as job
import repeat_moved
from validate_cells import parse_line

MORNINGS = 3                                # tries for one release; after that a person or the weekday
TAKEN = 2                                   # release mornings of one week on which the machine is taken
LATE = datetime.timedelta(minutes=60)       # a firing that starts later than this after its time has lost its hours
TAG = re.compile(r"b\d+|v\d+\.\d+\.\d+")


class Nothing(Exception):
    """This firing has nothing to measure, and that is no failure: the words of its ledger line."""


def names(releases):
    return ", ".join(f"{runtime} {tag}" for runtime, tags in sorted(releases.items()) for tag in tags)


def said(first, again):
    """The releases of a morning: those without a session yet, and those whose change a second one decides."""
    return ", ".join(filter(None, (names(first or {}), again and f"{names(again)} once more")))


def read_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def note(key, **changes):
    """Changes these entries of the machine's note, logs/dashboard-job/<key>-release.json."""
    path = Path(job.LOG_DIR, f"{key}-release.json")
    os.makedirs(path.parent, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps({**read_json(path), **changes}, indent=1) + "\n", encoding="utf-8")
    os.replace(part, path)


def booked(key):
    """[FROM, UNTIL] of the morning that stands in the timetable (YYYY-MM-DDTHH:MM), or []."""
    return read_json(Path(job.LOG_DIR, f"{key}-release.json")).get("booked") or []


def book(key, command, start, until, morning):
    """Enters the hours of a morning in the timetable: `command` booked FROM UNTIL RELEASES. Once: a morning that stands there already
    is not entered again. -> why they do not stand there, or ""."""
    hours, there = [f"{t:%FT%H:%M}" for t in (start, until)], booked(key)
    if there and there[0] <= hours[0] < there[1]:
        return ""
    if not command:
        return "no command \"book\" is named for it"
    rc, out = job.sh([*map(os.path.expanduser, command), "booked", *hours, str(morning)], timeout=60)
    if rc:
        return job.one_line(f"exit {rc}: {out.strip() or '(no word)'}", 160)
    note(key, booked=hours)
    return ""


def free(key, command, now):
    """Takes a morning that has begun out of the timetable: `command` free FROM UNTIL. When that fails the next firing tries it again."""
    hours = booked(key)
    if not hours or f"{now:%FT%H:%M}" < hours[0] or not command:
        return
    rc, out = job.sh([*map(os.path.expanduser, command), "free", *hours], timeout=60)
    if rc:
        job.log(f"the hours {' to '.join(hours)} still stand in the timetable (exit {rc}: {job.one_line(out, 160)})")
    else:
        note(key, booked=[])


def admitted(key):
    """[(folder, SESSION.json)] of the machine's admitted lists, the oldest first."""
    found = [(path.parent, read_json(path)) for path in Path(job.ROOT, "results", "raw").glob(f"*-dashboard-v1-{key}*/SESSION.json")]
    return sorted(((folder, s) for folder, s in found if s.get("device_key") == key and s.get("admitted") is True),
                  key=lambda x: str(x[1].get("started")))


def measured(folder, session):
    """{(runtime, release)} a list named when it ran. A list from before SESSION.json said it: those of its records."""
    if isinstance(session.get("releases"), dict):
        return {(runtime, tag) for runtime, tags in session["releases"].items() for tag in tags}
    found = set()
    for path in folder.glob("*.jsonl"):
        with path.open(encoding="utf-8") as lines:
            try:
                record = json.loads(next(lines))
            except (StopIteration, ValueError):
                continue
        tag = TAG.match(str(record.get("engineVersion")))
        runtime = next((r for r in ("litert-lm", "llama.cpp") if str(record.get("runtime")).startswith(r)), None)
        if tag and runtime:
            found.add((runtime, tag[0]))
    return found


def moved(schedule, key, dev, now):
    """The rows of the machine's lists that another session has to decide (repeat_moved.Due), the ones to measure first in front. A
    release that has become the pinned one has no row beside it, and waits for the weekday. A fault here costs the machine nothing else."""
    def version(row):       # llama.cpp's Windows records name the archive: b13642-win-cpu-x64
        tag = TAG.match(row["engine_version"] or "")
        return dict(row, engine_version=tag[0]) if tag else row
    try:
        rows = [version(r) for r in job.load_rows() if r["device"] == dev["identifier"]]
        return [d for d in repeat_moved.due(job, schedule, key, dev, now, rows, wanted=False) if d.old]
    except Exception as exc:  # noqa: BLE001
        job.log(f"WARN what moved on {key} could not be read: {type(exc).__name__}: {job.one_line(exc)}")
        return []


def again_rows(moved, lines):
    """[(the row that moved, [the rows to measure for it])], the one that moved most first, as repeat_moved weighs it: how far the change goes
    beyond what the place moves by itself. moved: Morning.moved; lines: the rows of the machine's lists. First the pinned row and the
    release's, then the other pinned rows of that model and task, on every engine: an order between two engines stands only when both come from
    one session. A row stands once."""
    pages = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history_page")
    if pages not in sys.path:
        sys.path.append(pages)
    from names import model_name        # one name for one model, whichever publisher's file an engine runs

    def what(line):
        _, _, model, task, opts = parse_line(line)
        return (model_name(model, opts.get("file", "")), task), opts
    pinned, out, seen = {}, [], set()
    for line in lines:
        cell, opts = what(line)
        if "beside" not in opts and "exclude" not in opts:
            pinned.setdefault(cell, []).append(line)
    for d in sorted(moved, key=lambda d: d.rank[-1]):
        pair = [line.split("#", 1)[0].strip() for line in (d.old, d.new)]
        rows = [row for row in dict.fromkeys(pair + pinned.get(what(pair[1])[0], [])) if row not in seen]
        seen.update(rows)
        out.append((d, rows))
    return out


class Morning:
    """What is due on a machine now, and whether this morning may take it.
    named: {a part's cells file: {runtime: [the releases it would measure now]}}."""

    def __init__(self, schedule, key, dev, named, now):
        self.schedule, self.key, self.now = schedule, key, now
        self.path = Path(job.LOG_DIR, f"{key}-release.json")
        lists = admitted(key)
        seen = {}           # {a part's cells file: {(runtime, release)}} of all its admitted lists: one may hold only some of the rows
        for folder, s in lists:
            if s.get("cells"):
                seen.setdefault(job.cells_key(s["cells"]), set()).update(measured(folder, s))
        self.due = {}       # {cells file: {runtime: [releases]}}
        for cells, releases in named.items():
            had = seen.get(job.cells_key(cells), set())
            new = {runtime: [t for t in tags if (runtime, t) not in had] for runtime, tags in releases.items()}
            new = {runtime: tags for runtime, tags in new.items() if tags}
            if had and new:
                self.due[cells] = new
        took = [(s["started"][:10], runtime, tag) for _, s in lists
                for runtime, tags in (s.get("release_morning") or {}).items() for tag in tags]
        monday = f"{job.week_start(now):%F}"
        self.asks, self.waits = {}, []      # the releases that may have this morning; why the other ones may not
        for runtime, tag in sorted({(r, t) for new in self.due.values() for r, tags in new.items() for t in tags}):
            day = next((day for day, r, t in took if (r, t) == (runtime, tag)), None)
            week = next((day for day, r, _ in took if r == runtime and day >= monday), None)
            if day:
                self.waits.append(f"{runtime} {tag} had its morning on {day}: the weekday measures what that one left out")
            elif week:
                self.waits.append(f"{runtime} {tag}: {runtime} had this week's morning on {week}")
            else:
                self.asks.setdefault(runtime, []).append(tag)
        had = {(runtime, tag) for _, s in lists for runtime, tags in (s.get("release_again") or {}).items() for tag in tags}
        self.moved = [d for d in moved(schedule, key, dev, now) if (d.new.split()[1], d.release) not in had]
        self.again = {}                     # the releases that may have a second morning, of the rows in moved
        for runtime, tag in sorted({(d.new.split()[1], d.release) for d in self.moved}):
            self.again.setdefault(runtime, []).append(tag)

    def __str__(self):
        """The releases this morning is for."""
        return said(self.asks, self.again)

    @property
    def left_over(self):
        """Whether all that is due has had its morning: a weekday slot measures the rest without asking anew."""
        return bool(self.due) and not self.asks

    def next(self, times):
        at = job.next_firing(times, self.now)
        return f"{at:%a %F %H:%M}" if at else "no slot"

    def tried(self):
        """The mornings on which one of these releases was tried and did not get the machine or gave no list. The mornings a release
        took to get its first session are not counted for its second."""
        note = read_json(self.path)
        same = any(tag in (note.get(what) or {}).get(runtime, ()) for what, now in (("releases", self.asks), ("again", self.again))
                   for runtime, tags in now.items() for tag in tags)
        return note.get("mornings") or [] if same else []

    def taken(self):
        """The release mornings of this week on which the machine was taken."""
        return [day for day in read_json(self.path).get("taken") or [] if day >= f"{job.week_start(self.now):%F}"]

    def take(self):
        """To be called when the machine is taken. The weekday's own slot is no release morning."""
        if self.extra():
            self.save(taken=sorted({*self.taken(), f"{self.now:%F}"}))

    def last(self, times):
        """The latest of these weekly times that is past."""
        return max((job.next_firing([t], self.now) - datetime.timedelta(days=7) for t in times), default=None)

    def extra(self):
        """Whether the firing of now is a release morning's, not one of the machine's own slots."""
        own, more = self.last(job.slot_times(self.schedule, self.key)), self.last(job.release_mornings(self.schedule, self.key))
        return more is not None and (own is None or more > own)

    def save(self, **changes):
        note(self.key, **changes)

    def why_not(self):
        """Why this firing has no morning to begin, or ""."""
        weekly = job.slot_times(self.schedule, self.key)
        if not (self.asks or self.again):
            return "; ".join(["no release waits for a morning", *self.waits])
        days = self.tried()
        if len(days) >= MORNINGS:
            return f"{self} was tried on {len(days)} mornings: it waits for the weekday, {self.next(weekly)}"
        if len(self.taken()) >= TAKEN and self.extra():
            return (f"the machine was taken on {TAKEN} mornings of this week ({', '.join(self.taken())}): {self} waits for the "
                    f"weekday, {self.next(weekly)}, or a morning of the next week")
        times = weekly + job.release_mornings(self.schedule, self.key)
        due = self.last(times)
        if self.now - due > LATE:
            return f"too late: this firing was due {due:%a %H:%M}; {self} waits for {self.next(times)}"
        return ""

    def missed(self, why, code):
        """A morning that gave no list -> (exit code, ledger verdict, words). It is no failure while the machine was only not free."""
        days = sorted({*self.tried(), f"{self.now:%F}"})
        self.save(releases=self.asks, again=self.again, mornings=days, why=why)
        weekly = job.slot_times(self.schedule, self.key)
        if len(days) < MORNINGS:
            words = (f"{self}, morning {len(days)} of {MORNINGS}: {why}; the next try by itself "
                     f"{self.next(weekly + job.release_mornings(self.schedule, self.key))}")
            return (job.EXIT_OK, job.NOTHING, words) if code == job.EXIT_BUSY else (code, job.VERDICT_NAME[code], words)
        return code, job.VERDICT_NAME[code], (
            f"{self} was not measured on {len(days)} mornings ({', '.join(days)}): {why}; the weekday slot of "
            f"{self.next(weekly)} measures it, or sooner by a person: ./bench dashboard-job {self.key}")
