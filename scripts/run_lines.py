#!/usr/bin/env python3
"""run_lines: one line per night and kind of machine, for anybody who reads this repository: did it start by itself, did it
end, how many rows got a number?

  python3 scripts/run_lines.py --write        add the lines of the days that are over (scripts/heartbeat.py starts this)
  python3 scripts/run_lines.py --show         print the lines that --write would add; writes nothing
  python3 scripts/run_lines.py --helped "lab phone" [--at "2026-12-24 02:33"]
                                              a person helped a night while it ran: its line says "person"

The lines stand in logs/dashboard-job/runs-nights.tsv and go out to the branch `heartbeat`, beside the file with the times
(docs/morning-check-v1.md, "One line per night"). Columns, with tabs: day, machine, started_by, ended, rows. runs-cloud-week.tsv
beside it has the same form: the morning check writes it from the lines of the week on rented phones
(scripts/week_news.py --lines); this script never touches it.

Nothing is guessed. A night counts as started by the schedule only when each of its runs left that word behind when it began
(logs/dashboard-job/started-by.tsv, dashboard_job.started_by) and nobody noted a help; otherwise it was a person. An end whose
reason fits no word of the list is "cause not known". A day gets its lines once it is over in UTC, each day and machine once,
and a line that stands is never changed. What cannot be read costs its own line, and the next morning tries again.

Off without the key run_lines_from (the first day, YYYY-MM-DD) in ops/local-paths.json.
"""
import argparse
import datetime
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

NIGHTS, CLOUD_WEEK = FILES = ("runs-nights.tsv", "runs-cloud-week.tsv")
HELPED = "helped.tsv"
HEAD = "day\tmachine\tstarted_by\tended\trows"
MACHINES = {"lab phone": ("android", "iphone"), "cloud phone": ("ddp",), "Mac": ("mac",), "Windows PC": ("windows",), "Linux": ("linux",)}
STOPPED = ("not reachable", "too warm", "no free hour", "file missing", "engine did not start", "time limit", "did not start", "cause not known")
AWAY, WARM, BUSY, FILE, ENGINE, TIME, NO_START, UNKNOWN = STOPPED
# the week on rented phones says how its own run ended (scripts/cloud_week/week.py): its lines stand in runs-cloud-week.tsv
WEEK_STOPPED = ("a part is missing", "the limit cut the list", "no number", "by hand")
LINE = re.compile(r"(\d{{4}}-\d\d-\d\d)\t((?:{0})(?:, (?:{0}))*)\t(?:schedule|person)\t(?:complete|stopped: (?:{1}))\t(?:0|[1-9]\d{{0,3}})".format(
    "|".join([*MACHINES, "phone"]), "|".join(STOPPED + WEEK_STOPPED)), re.A)
PHONES = ("android", "iphone", "ddp")
DAYS_BACK = 7       # a line that could not be made for so many days is not tried again
HOUR = datetime.timedelta(hours=1)
BEFORE, AFTER = HOUR, 3 * HOUR      # a run by hand counts to a night when it began so long before or after one of the night's times
# the word for a run that did not end by itself: by the job's verdict, else by what its reason says
WARM_WORDS = re.compile(r"thermal|throttl|too warm|frequency capped|\bHOT\b", re.I)
BY_VERDICT = {"BUSY": BUSY, "LOST": BUSY, "TIMEOUT": TIME}
BY_WORDS = ((AWAY, re.compile(r"not visible to adb|adb state|not available to devicectl|lockState|phone is locked|unauthorized|not paired|no devices"
                              r"|device (?:offline|lost|'?\S+'? not found)|does not answer|unreachable|Connection (?:refused|closed|timed out)", re.I)),
            (FILE, re.compile(r"not on the phone|not staged|not in this checkout|not installed|No such file|unreadable", re.I)),
            (ENGINE, re.compile(r"did not start|cannot execute|dlopen|exit 12[67]\b", re.I)))


def key_of(line):
    """(day, machines) of a line of exactly the form, else None."""
    m = LINE.fullmatch(line)
    return (m[1], m[2]) if m and len(set(m[2].split(", "))) == m[2].count(",") + 1 else None


def added(there, here, each_run=False):
    """The text `there` with those lines of `here` whose day and machine it does not have yet -> (the text, how many, lines that are
    of no known form). Nothing that stands changes. With each_run, for the week on rented phones: every line that is not there as a
    whole. A line of the week is one run, and two runs can end on one day."""
    have, new, odd = {ln if each_run else key_of(ln) for ln in there.splitlines()}, [], 0
    for ln in here.splitlines():
        key = key_of(ln) and (ln if each_run else key_of(ln))
        if key and key not in have:
            have.add(key)
            new.append(ln)
        elif not key and ln.strip() and ln != HEAD:
            odd += 1
    return ((there or HEAD + "\n") + "".join(f"{ln}\n" for ln in new) if new else there), len(new), odd


def run_name(row):
    """What a ledger line ran, by its folder: the same for the look at the anchor and the list after it, on any day, and for the list's
    second run of a day (-r2); "" without a folder."""
    return re.sub(r"^\d{4}-\d\d-\d\d-|-r\d+(?=(?:-anchor)?-\w+$)|-anchor(?=-\w+$)", "", os.path.basename(row["campaign"] or ""))


def machines_of(row, keys):
    """Those of `keys` that a ledger line speaks of: its own, or those that a line of the shared firing names."""
    return keys & (set(re.findall(r"[\w-]+", row["words"])) if row["device"] == "auto" else {row["device"]})


def why(verdict, words):
    """One word of the list for a run that did not end by itself."""
    if WARM_WORDS.search(words or ""):
        return WARM
    return BY_VERDICT.get(verdict) or next((word for word, rx in BY_WORDS if rx.search(words or "")), UNKNOWN)


def utc_day(t):
    """The UTC day of a local time without an offset, as the job writes them."""
    return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d")


class Nights:
    """What this computer's own files say about the nights since `first` (a UTC day)."""

    def __init__(self, first, now):
        import dashboard_job as job
        import night_report as night
        self.job, self.night, self.now = job, night, now
        self.schedule = night.read_json(job.SCHEDULE, {})
        import other_repository
        hidden = other_repository.keys(job.ROOT)
        if hidden:
            self.schedule["devices"] = {k: v for k, v in self.schedule["devices"].items() if k not in hidden}
            self.schedule["slots"] = [s for s in self.schedule.get("slots", []) if s.get("only") not in hidden]
        job.device_ids.merge(self.schedule["devices"])
        job.register_devices(self.schedule)
        since = datetime.datetime.strptime(first, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).astimezone().replace(tzinfo=None)
        # a line that says OK and names no folder is no run: a look for empty cells that found no time, for example
        self.rows = [r for r in night.ledger_rows(since - 24 * HOUR, now) if not night.no_sitting(r) and (r["campaign"] or r["verdict"] != "OK")]
        self.sessions = night.load_sessions(since)
        self.starts = [f for f in (ln.split("\t") for ln in night.read_lines(os.path.join(job.LOG_DIR, job.STARTED_BY))) if len(f) == 4 and night.when(f[0])]
        self.helped = {(utc_day(night.when(f[0])), f[1]) for f in (ln.split("\t") for ln in night.read_lines(os.path.join(job.LOG_DIR, HELPED)))
                       if len(f) == 2 and night.when(f[0])}

    def due(self, day, only):
        """The local times of a UTC day at which the firing of `only` (None: the shared one) is due."""
        begin = datetime.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).astimezone().replace(tzinfo=None)
        return [t for t in self.night.slot_times(self.schedule, only, begin - HOUR / 3600, begin + 24 * HOUR) if utc_day(t) == day]

    def by(self, row):
        """Who started the run of a ledger line: its own note, else that of the firing that began then; without a note a person."""
        at = f"{row['started']:%F %T}"
        said = [f[3] for f in self.starts if f[1] == "line" and f[0] == at and f[2] == row["device"]] or [
            f[3] for f in self.starts if f[1] == "firing" and f[2] == row["device"] and abs(self.night.when(f[0]) - row["started"]) < HOUR / 30]
        return said[0] if said and set(said) in ({"schedule"}, {self.job.BY_DAY}) else "person"

    def numbers(self, name, session):
        """{(device, row)} of a list that got a number, by its own records; the look at the anchor before a list is none."""
        if session.get("phase") == "anchor" or not session.get("admitted"):
            return set()
        # a list outside the checkout stands in the record without the user's name (dashboard_post)
        cells = re.sub(r"^/(?:Users|home)/USER(?=/)", lambda _: os.path.expanduser("~"), session["cells"])
        want, have = self.job.cells_measured(os.path.join("results", "raw", name), cells, session["platform"],
                                             session["device_identifier"], session["device_key"], numbers=True)
        return {(session["device_key"], row) for row in set(want) & set(have)}

    def made_good(self, row, rows, mine, lists):
        """Whether a run that failed ran again to its end in the same night. A phone's firings go on with what is left, so a later one
        that ended is enough. Elsewhere each run is a list of its own: the same list has to have ended later."""
        later = [r for r in rows if r["device"] == row["device"] and r["started"] > row["started"] and r["exit"] in ("0", "")]
        if self.platform(row["device"]) in PHONES:
            return bool(later)
        own = [lists[d["device_key"], d.get("cells")] for d in mine.values() if self.night.sitting_of([row], d)]
        if own:
            return all(d.get("verdict") == "COMPLETED" and d["at"] > row["ended"] for d in own)
        return bool(run_name(row)) and any(run_name(r) == run_name(row) for r in later)

    def platform(self, key):
        return (self.schedule["devices"].get(key) or {}).get("platform")

    def not_come(self, day, key, came):
        """When the timer of a machine should have come on this day and did not, else None. It is said only of a timer that came
        before: one that nobody switched on yet is not late. The shared firing stands in for a phone, and it is the Mac's own."""
        attached = self.platform(key) in ("android", "iphone", "mac")
        due = self.due(day, key) or (self.due(day, None) if self.platform(key) == "mac" else [])
        who = {key, "auto"} if attached else {key}
        before = due and any(f[1] == "firing" and f[2] in who and f[3] == self.job.BY_TIMER and self.night.when(f[0]) < min(due) for f in self.starts)
        return min(due) if before and not who & came else None

    def line(self, day, machine):
        """The line of a machine for a UTC day, None when it had nothing to do."""
        keys = {k for k, d in self.schedule["devices"].items() if d.get("platform") in MACHINES[machine]}
        times = [t for only in {s.get("only") for s in self.schedule.get("slots") or []} for t in self.due(day, only)]

        def at_night(by, started):      # what a phone's timer by day starts belongs to no night
            return by == "schedule" or by != self.job.BY_DAY and any(t - BEFORE <= started <= t + AFTER for t in times)
        rows = [r for r in self.rows if utc_day(r["ended"]) == day and machines_of(r, keys) and at_night(self.by(r), r["started"])]
        began = [(self.night.when(f[0]), f[2], f[3]) for f in self.starts if f[1] == "firing" and f[2] in {*keys, "auto"} and utc_day(self.night.when(f[0])) == day]
        # it began and neither ended nor said a word: the computer went off, or somebody killed it
        died = [(at, k, by) for at, k, by in began if k in keys and at_night(by, at)
                and not any(f[1] == "end" and f[2] == k and self.night.when(f[0]) >= at for f in self.starts)
                and not any(r["device"] == k and r["started"] >= at for r in self.rows)]
        mine = {n: d for n, d in self.sessions.items() if d.get("device_key") in keys and d.get("phase") != "anchor" and (
            self.night.sitting_of(rows, d) or utc_day(d["at"]) == day and any(k == d["device_key"] and at <= d["at"] for at, k, _ in died))}
        for r in rows:
            if r["verdict"] == "OK" and r["device"] in keys and not any(self.night.sitting_of([r], d) for d in self.sessions.values()):
                raise ValueError(f"the records of the run of {r['device']} at {r['started']:%F %H:%M} are not here")
        lists = {}          # the last run of each list decides: one that was cut and ran again by itself ended
        for name, d in sorted(mine.items(), key=lambda x: x[1]["at"]):
            lists[d["device_key"], d.get("cells")] = d
        # reasons, each with its time: a list that did not end by itself; a run that failed, before its list or after it, and was not made
        # good; a firing that vanished; a timer that never came. A phone's firing that only found it busy takes nothing from lists that
        # ended: the next one goes on with what is left. Elsewhere it was a list of its own that did not run.
        broke = [(d["at"], why(d.get("verdict"), str(d.get("reason") or ""))) for d in lists.values() if d.get("verdict") != "COMPLETED"]
        for r, k in ((r, k) for r in rows if r["exit"] not in ("0", "") for k in machines_of(r, keys)):
            if r["verdict"] == "BUSY" and self.platform(k) in PHONES and any(k == key for key, _ in lists):
                continue
            if not self.made_good(dict(r, device=k), rows, mine, lists):
                broke.append((r["ended"], why(r["verdict"], r["words"])))
        broke += [(at, UNKNOWN) for at, _, _ in died]
        came = {k for at, k, by in began if at_night(by, at)} | {r["device"] for r in rows}
        broke += [(at, NO_START) for at in (self.not_come(day, k, came) for k in keys - self.night.lent_out()) if at]
        if not broke and not lists:
            return None
        by = "person" if (day, machine) in self.helped or "person" in [self.by(r) for r in rows] + [by for _, _, by in died] else "schedule"
        rows_with_number = len(set().union(*(self.numbers(n, d) for n, d in mine.items())))
        return "\t".join((day, machine, by, f"stopped: {min(broke)[1]}" if broke else "complete", str(rows_with_number)))


def new_lines(first, there, now):
    """([the lines that are missing for the days that are over], [what could not be made])."""
    have, out, failed = {key_of(ln) for ln in there.splitlines()}, [], []
    today = now.astimezone(datetime.timezone.utc).date()
    first = max(first, f"{today - datetime.timedelta(days=DAYS_BACK)}")
    days = [f"{today - datetime.timedelta(days=n)}" for n in range(DAYS_BACK, 0, -1)]
    if not any(day >= first for day in days):
        return out, failed
    nights = Nights(first, now)
    for day in days:
        for machine in MACHINES:
            if day < first or (day, machine) in have:
                continue
            try:
                line = nights.line(day, machine)
                if line and key_of(line) != (day, machine):
                    raise ValueError("the line has not the form")
                out += [line] if line else []
            except Exception as e:  # noqa: BLE001 - one line less, the others stand
                failed.append(f"{day} {machine}: {type(e).__name__}: {nights.job.one_line(e, 200)}")
    return out, failed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--write", action="store_true", help="add the missing lines")
    what.add_argument("--show", action="store_true", help="print the missing lines, write nothing")
    what.add_argument("--helped", choices=sorted(MACHINES), help="note that a person helped this machine's night")
    ap.add_argument("--at", metavar="'YYYY-MM-DD HH:MM'", help="with --helped: when that was, local time (default: now)")
    args = ap.parse_args(argv)
    import dashboard_job as job
    now, path = datetime.datetime.now(), os.path.join(job.LOG_DIR, NIGHTS)
    if args.at and not args.helped:
        ap.error("--at goes with --helped")
    if args.helped:
        try:
            at = datetime.datetime.strptime(args.at, "%Y-%m-%d %H:%M") if args.at else now
        except ValueError:
            ap.error("--at: YYYY-MM-DD HH:MM")
        with open(os.path.join(job.LOG_DIR, HELPED), "a", encoding="utf-8") as fh:
            fh.write(f"{at:%F %T}\t{args.helped}\n")
        print(f"noted: the line of {utc_day(at)} (UTC) for {args.helped} will say \"person\"")
        return 0
    import night_report as night
    first = str(night.read_json(job.LOCAL_PATHS, {}).get("run_lines_from") or "")
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", first):
        print("off: no first day (run_lines_from in ops/local-paths.json)")
        return 0
    there = ""
    if os.path.exists(path):        # one that cannot be read is not written over
        with open(path, encoding="utf-8") as fh:
            there = fh.read()
    lines, failed = new_lines(first, there, now)
    if args.show:
        print("\n".join(lines) or "nothing new")
    elif lines:
        night.write_whole(path, added(there, "\n".join(lines))[0])
        print(f"{len(lines)} new")
    for words in failed:
        print(f"no line: {words}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
