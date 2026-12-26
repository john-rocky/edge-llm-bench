#!/usr/bin/env python3
"""./bench cloud-week: LiteRT-LM beside other runtimes on the same phones, every week, in your own Cloud project.

    ./bench cloud-week --dry-run            the jobs with minutes and dollars; no account, nothing billed
    ./bench cloud-week --first              one phone, one model: a first result in about 20 minutes, under a dollar
    ./bench cloud-week                      what is due today; nothing when nothing is
    ./bench cloud-week --stop               cancel what runs and end the run

Settings: cloud-week.json (copy cloud-week.example.json). Text: docs/cloud-week.md.

Any scheduler may call it as often as it likes: a week is measured and paid once, two calls at a time get one run, and
a run that was cut off is taken up where it stopped. The last line says what happened. No line holds a speed, because
the log of a public repository is public; the numbers are in the results folder and in the bucket.

Exit codes: 0 complete, nothing due, or another start works on it; 1 a part is missing, or a text for the setting tell did
not go out; 2 settings or sign-in wrong, nothing billed; 3 the limit cut the list; 4 no number at all.
"""
import argparse
import contextlib
import glob
import importlib
import io
import itertools
import json
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import uuid
import zlib

import settings
import before_paid_job
import changed
import cloud
import first_look
import release
import run_cell
import run_ddp
import session
import measured_files        # scripts/, on the path since settings
from cloud_week import archives
from engine_bisect_lib.digest_falls import typed
from release import same_row
from store import Bucket, Folder, MissingBucket, StoreError, read_doc, write_doc
try:
    import schedule                 # starts the command every night on this computer
except ImportError:
    schedule = None

BENCH = os.path.join(settings.ROOT, "bench")
DAY, SLACK = 86400, 12 * 3600       # a scheduler that comes a little early does not lose a day
AGAIN_S, MORE_TRIES = 6 * 3600, 2   # a run that gave no number does not use up the week: the next tries
LATE_S = 36 * 3600                  # a run that begins so long after its day is told as late
# the limits of a Mac's week leave this model for a later one (this_mac.py, cut)
LATER = re.compile(r"left out: \S+ (GB of files|minutes) do not fit into what is left of the (\S+) (?:GB|hours) of a week")
MOST_NIGHTS = 4                     # so often at most the pinned build runs beside a newer one, when their pairs do not count
UNLIKE = ("other-protocol", "other-run", "other-flavor", "other-model", "model-unknown")      # why two Mac programs never make a pair (scripts/mac_beside.py)
MONTH = 28 * DAY                    # so often what the limit leaves out is told again
LOOK_S = 36 * 3600                  # a look is over after this time, and none begins so short before a week
FIRST_S = 20 * 3600                 # --first measures one phone once in this time
DRIVERS = {"android": "android", "iphone": "iphone", settings.THIS_MAC: "this_mac", settings.THIS_PHONE: "this_phone"}
CHANGED = 10                        # ./bench digest: something changed
WORDS = {0: "complete", 1: "a part is missing", 3: "the limit cut the list", 4: "no number"}
ALIVE_S = 30                        # a sign of life has only one line to send
CALL_S = 1800                       # so long a command of the settings may take
STUCK = "stuck"                     # the name of the text that a run is not finished
WAITS, GOES_ON = "waits", "goes-on"  # ... that a computer of your own is not quiet; that the run goes on beside what keeps it busy
OF_THAT_TIME = STUCK, WAITS, GOES_ON      # none of these goes out late: by then it may be over
MODELS, RELEASES = "list of models", "index of releases"        # what a run takes from the newest main
KINDS = {".csv": "text/csv", ".html": "text/html", ".txt": "text/plain; charset=utf-8", ".json": "application/json"}
RUN_HEAD = "day\tmachine\tstarted_by\tended\trows"    # runs.tsv, one line for each run that is over (Week.run_line)
SCHEDULED = "EDGE_LLM_BENCH_SCHEDULED"     # the mark of a start by a timer on a computer (schedule.py)


class Cut(BaseException):
    """The computer or its scheduler ends this start."""


class Log:
    """The lines for the screen, without the names of the project and the bucket."""

    def __init__(self, s):
        self.out = sys.stdout
        self.hide = [(s["project"], "<project>"), (s["bucket"].removeprefix("gs://").split("/")[0], "<bucket>")]

    def clean(self, text):
        for name, word in self.hide:
            if name:
                text = text.replace(name, word)
        # A whole JSON document comes here too: a backslash or a double quote mark that went with a name would break it.
        text = re.sub(r"projects/[^/\s'\"\\]+", "projects/<project>", text)
        # Google's own sentences and accounts name a project by its number
        return re.sub(r"(?i)(project(?:[ _]?(?:number|id))?(?:[ '=:/]|%3d)+|\bservice-)\d+|\b\d+(?=-compute@)", lambda m: f"{m[1] or ''}<number>", text)

    def __call__(self, line):
        print(f"{time.strftime('%H:%M:%S')} {self.clean(str(line))}", file=self.out, flush=True)


def campaign(series, device):
    """The same middle of a folder name for a new run and for the search through earlier ones."""
    return f"{series}-{device}" if device == settings.THIS_PHONE else f"cloud-{series}-{device}"


class Context:
    """What a device driver gets: plan(ctx) and run(ctx, planned) are its two functions."""

    def __init__(self, week, device):
        claim = week.claim
        self.run, self.store, self.cloud, self.log, self.index = week.run, week.store, week.cloud, week.log, week.index
        path = settings.list_of(week.s, device, claim["kind"] == "first")
        self.own_list = release.ours(path)      # the bench's own: its first models only, on the pinned builds
        android = [d for d in claim["devices"] if settings.kind_of(d) == "android"]
        self.scheduled = by_schedule()
        self.stopped = week.stopped
        self.first = claim["kind"] == "first"
        self.second_jobs = claim["kind"] == "week" and (android[:1] == [device] or device == settings.THIS_PHONE)     # those of the bench's own list run on one phone
        self.phones, older = max(1, sum(map(settings.in_cloud, claim["devices"]))), {}      # {what: why this run does not have the newest one}
        if week.s["new_models"]:
            original = path
            path, older[MODELS] = week.newest(path)
            if device == settings.THIS_MAC:
                self.new_mac_list = path != original and os.path.basename(path) == "mac-weekly-v1.cells"
        if week.s["new_releases"] and claim["kind"] != "first":
            older[RELEASES] = week.index.get("older")
            if device == settings.THIS_MAC:
                previous = week.driver(device).sessions(os.path.join(week.s["results"], "raw"), week.run)
                if previous:
                    older[RELEASES] = previous[0][1]["list"].get("older", {}).get(RELEASES)
        older = {what: why for what, why in older.items() if why}
        self.older = {"older": older} if older else {}
        if claim.get("omitted"):
            self.older["omitted"] = claim["omitted"]      # goes with the list into the plan, which a later start of this run keeps
        # what the run does without: [must a person do something about it?, the sentence]; the plan keeps it
        self.less = [*week.less, *([True, why] for why in older.values())]
        # here: the cells file of this device in this run; --first is one model on the pinned builds, whatever is new
        self.settings = {**week.s, "lists": {device: path}, "new_releases": week.s["new_releases"] and claim["kind"] != "first"}
        self.keep = week.lease.keep if week.lease else (lambda: None)
        self.tell = week.waits
        self.device, self.dry_run, self.results, self.date = device, week.dry_run, week.s["results"], claim["started"][:10]
        self.aside = claim.get("aside", ())
        # Jobs absent during a default comparison return on the new version alone once the
        # comparison ends. Otherwise they would start a new comparison under the normal limit.
        self.alone_versions = {rt: tag for rt, tag in claim.get("newer", {}).items()
                               if "aside" in claim and rt not in claim["releases"]}
        self.measured = measured_beside(self.results, device)
        self.again = alone_again(self.results, week.series, device) if claim["kind"] == "week" and self.settings["new_releases"] else {}
        again = any(run != week.run and c["epoch"] <= claim["epoch"] and c["started"][:10] == self.date
                    and c["kind"] == claim["kind"] and device in c["devices"] for run, c in week.runs.items())
        # the runs before this one that measured on this device and gave numbers, the last one first
        self.earlier = [run for run, c in reversed(week.runs.items())
                        if run != week.run and device in c["devices"] and (c["end"] or {}).get("numbers")]
        # what the next call may heal stops this one; a look has less time (lifetime) and goes on without it on its second day
        self.patient = self.store.now() - claim["epoch"] < (DAY - SLACK if claim["kind"] == "release" else LATE_S)
        self.name = f"{self.date}-{campaign(week.series, device)}" + (f"-r{week.run}" if again else "")

    def folder(self, platform):
        """The results folder of this device in this run: every start of the run gets the same one."""
        return os.path.join(self.results, "raw", f"{self.name}-{platform}")


class Week:
    """One start of the command, working on one run. The claim holds the devices and lists the run began with, and the limit
    it cannot go above."""

    def __init__(self, s, log, store, run, claim, lease, runs, index, dry_run=False):
        now = s["dollars_per_release"] if claim["kind"] == "release" else settings.limit_of(s, bool(claim["releases"]))
        limit = min(claim["limit"], now)        # a lower one in the settings holds at once
        self.s = {**s, "lists": claim["lists"], "dollars_per_week": limit, "dollars_per_minute": settings.price_of(s, store.now()),
                  **first_look.alone(claim)}
        if "models" in claim:
            self.s["models"] = claim["models"]
        elif claim["kind"] == "week":
            # Older claims saved the devices but relied on the checkout for the default counts.
            old = {"android": 6, "iphone": 5, "tokay-35": 5}
            self.s["model_defaults"] = old
            if s.get("default_models"):
                self.s["models"] = old
            self.s["legacy_week"] = (claim["devices"] == list(settings.PHONES) and self.s["models"] == old and not s["engines"])
        self.own_price = bool(s["dollars_per_minute"])
        self.log, self.store, self.run, self.claim, self.lease = log, store, run, claim, lease
        self.name = run                     # its files in the bucket, page/<name>.*
        self.runs, self.index, self.dry_run = runs, index, dry_run
        self.series = s["name"] if claim["kind"] == "week" else claim["kind"]      # the word in the names of its results folders
        self.made, self.unmade = [], {}     # the files of the page folder and the table that this start wrote; {what it could not: why}
        self.untold = False                 # a text for the setting tell did not go out
        self.unhooked = []                  # the folders for which the command of the setting hook failed, each with the reason
        self.older = {}                     # {device: {MODELS or RELEASES: why it went without the newest one}}
        self.less, self.lists = [], {}      # what the run did without, as in a Context, and is no device's; {list of this repository: its newest one}
        # a release run has a purse of its own; every other run shares the purse of its week
        others = [r for r, c in runs.items() if r != run and "release" not in (c["kind"], claim["kind"])
                  and abs(claim["epoch"] - c["epoch"]) < 7 * DAY - SLACK]
        paid = any(settings.in_cloud(d) for d in claim["devices"])
        self.cloud = cloud.Cloud(self.s, store, run, claim, lease, others, log) if paid else None
        self.late = store.now() - claim["epoch"] > lifetime(s, claim)
        self.failed_runs = []  # rows with a number despite some failed runs
        self.worse = []      # the numbers of the page that got worse, as changes.json has them
        if self.late and self.cloud:
            self.cloud.shut = cloud.LEFT

    # ------------------------------------------------------------ the devices
    def driver(self, device):
        return importlib.import_module(DRIVERS[settings.kind_of(device)])

    def newest(self, path):
        """release.newest_list(), once for the phones that share a list."""
        if path not in self.lists:
            self.lists[path] = release.newest_list(path, os.path.join(self.s["results"], "log", f"{self.run}-lists"), self.log)
        return self.lists[path]

    def ask(self, device, call):
        """call() of the device's driver, else the answer "failed": an error of one device does not stop the others."""
        try:
            with self.aside():
                return call()
        except (cloud.Lost, cloud.NoAnswer, StoreError, Cut, KeyboardInterrupt):
            raise        # the run stays open: what was paid is fetched by the next start
        except (Exception, SystemExit) as exc:  # noqa: BLE001
            words = self.log.clean(str(exc)) or type(exc).__name__
            self.note(traceback.format_exc())
            return {"state": "failed", "folders": [], "line": words.splitlines()[0][:300], "why": words.splitlines()[0][:300]}

    def measure(self, devices):
        """{device: the answer of its driver}. All phones are planned first: their jobs run side by side, and the limit
        cuts them by model and not by phone."""
        ctx = {device: Context(self, device) for device in devices}
        plans = {device: self.ask(device, lambda d=device: self.driver(d).plan(ctx[d])) for device in devices}
        if disk := plans.get(settings.THIS_MAC, {}).get("disk"):
            self.log(disk)
            for part in plans[settings.THIS_MAC]["parts"]:
                if part["note"]:
                    self.log(f"{part['name']}: {part['note']}")
        self.older = {device: p["list"]["older"] for device, p in plans.items() if p.get("list", {}).get("older")}
        jobs = in_order({d: p["parts"] for d, p in plans.items() if "parts" in p and settings.in_cloud(d)})
        if jobs:
            if not (self.cloud.shut or self.stopped() or self.store.list(f"state/{self.run}/jobs/")) and (words := without_a_job(self.cloud, jobs)):
                raise SystemExit(words)         # the limit in the settings is lower now than when the run began
            with self.aside():
                self.cloud.run_all(jobs)
        answers = {device: self.answer(device, plans[device] if "state" in plans[device] else
                                       self.ask(device, lambda d=device: self.driver(d).run(ctx[d], plans[d]))) for device in devices}
        for device, answer in answers.items():
            if answer.get("open") and "open_rows" not in answer and "parts" in plans[device]:  # the run could not start after planning
                answer["open_rows"] = sum(len(part["rows"]) for part in plans[device]["parts"])
            answer["less"] = [*plans[device].get("less", ctx[device].less), *answer.get("less", [])]
        return answers

    def answer(self, device, answer):
        self.log(answer["line"] if answer["line"].startswith(device) else f"{device}: {answer['line']}")
        # a computer of your own measures when it is free: what is left of its list is for the next call
        answer.setdefault("open", not settings.in_cloud(device) and answer["state"] == "partial")
        return answer

    @contextlib.contextmanager
    def aside(self):
        """What the drivers and tools print holds speeds: it goes to a file of the results folder."""
        os.makedirs(os.path.join(self.s["results"], "log"), exist_ok=True)
        with open(os.path.join(self.s["results"], "log", f"{self.run}.txt"), "a", buffering=1) as fh, \
                contextlib.redirect_stdout(fh), contextlib.redirect_stderr(fh):
            yield

    def note(self, text):
        with self.aside():
            print(self.log.clean(text))

    # ------------------------------------------------------------ after the devices
    def make(self, what, files, *command, good=(0,)):
        """A command of this repository that writes these files of the results folder, its output in the run's log file -> did it?
        A file that it did not write may be there from an earlier run: only those in self.made go out as this run's."""
        with self.aside():
            done = subprocess.run([sys.executable, *command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            print(done.stdout)
        if done.returncode in good:
            self.made += [name for name in files if os.path.isfile(os.path.join(self.s["results"], name))]
            return True
        self.log(f"{what} was not made: the reason is in log/{self.run}.txt, here and in the bucket")
        words = (done.stdout.strip().splitlines() or [f"exit code {done.returncode}"])[-1]
        self.unmade[what] = self.log.clean(words.replace(self.s["results"] + os.sep, ""))[:200]
        return False

    def fetch_earlier(self):
        """The results of earlier runs that are in the bucket and not on this computer: the page shows them too."""
        raw = os.path.join(self.s["results"], "raw")
        for name, _ in self.store.list("raw/") if self.s["cloud"] else []:
            folder = os.path.join(raw, os.path.basename(name).removesuffix(".tar.gz"))
            if name.endswith(".tar.gz") and not os.path.isdir(folder):
                if self.lease:
                    self.lease.keep()
                os.makedirs(raw, exist_ok=True)
                try:
                    with tempfile.TemporaryDirectory(dir=raw, prefix=".fetch-") as scratch:
                        with tarfile.open(fileobj=io.BytesIO(self.store.read(name))) as tar:
                            tar.extractall(scratch, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
                        os.rename(os.path.join(scratch, os.path.basename(folder)), folder)
                except (tarfile.TarError, EOFError, FileNotFoundError, zlib.error) as exc:
                    self.log(f"{name}: not readable ({type(exc).__name__}), left out")
                    self.less.append([True, f"The results in {self.store.at(name)} cannot be read, so nothing is compared with them. "
                                            "Put a good copy of this file into the bucket, or delete it there."])

    def pages(self, folders):
        """The summary table, the page and the short text over everything in the results folder. Each folder of this
        run gets the text and what changed in it -> "news": a number of these folders changed, is lower in a way that
        only a second run can decide, or this is that second run and shows it too, or some runs of a version crashed for the
        first time; "over": the second run does not show the lower number; else """""
        results, cells, waiting, over, kind, link, left_out = self.s["results"], [], set(), set(), "", "", []
        about = ["--results", results, *(["--subject", self.s["subject"]] if self.s["subject"] else [])]
        about += ["--next", self.next_session()] if self.next_session() else []
        self.make("the summary table", ["summary/device-runs.csv"], os.path.join(settings.ROOT, "scripts", "build_summary.py"),
                  "--raw-dir", os.path.join(results, "raw"), "--out-dir", os.path.join(results, "summary"))
        if self.s["cloud"]:     # what an earlier start of this run left in the bucket stays as it is, and a text names files of its own start
            self.name = next(n for n in (self.run, *(f"{self.run}-{k}" for k in range(2, 100))) 
                             if all(self.store.size(f"page/{n}{end}") is None for end in (".html", ".json")))
        if self.make("the page", ["page/index.html"], BENCH, "page", *about):
            link = self.s["page_url"] or (self.page_link() if self.s["cloud"] else "")
        # the newest changes.json is another one after the next run: a command in the text names the file that stays
        file = (f"gs://{self.store.bucket}/{self.store.at(f'page/{self.name}.json')}" if self.s["cloud"] and not self.s["page_url"] else
                typed(os.path.join(folders[0] if folders else os.path.join(results, "page"), "changes.json")))
        told = self.make("the short text", ["page/digest.txt", "page/changes.json"], BENCH, "digest", *about, "--changes", file,
                         *(["--link", link] if link else []), good=(0, CHANGED))
        if told:
            with open(os.path.join(results, "page", "changes.json")) as fh:
                found = json.load(fh)
            cells, left_out = found["cells"], [c for c in found["not_counted"] if c["cell"]]
            waiting, over = ({c["now"]["sitting"] for key in keys for c in found[key] if c["tell"]} for keys in (("open", "still", "moved", "other_files", "slower_again"), ("back", "back_alone")))
            self.failed_runs = found["failed_runs"]
            waiting |= {m["sitting"] for m in self.failed_runs if m["tell"]}
            self.worse = [c for c in cells if c["direction"] in ("slower", "more")]
        fallback = ""
        for folder in folders:
            path = os.path.join(folder, "SESSION.json")
            if os.path.isfile(path):
                with open(path) as fh:
                    doc = json.load(fh)
                if doc.get("device") == settings.THIS_MAC:
                    fallback = doc["mac"].get("release", {}).get("fallback", "")
                doc["changed"] = [c for c in cells if c["now"]["sitting"] == os.path.basename(folder)] if told else None
                doc["pairs_not_counted"] = sorted({c["cell"]["row"] for c in left_out if c["sitting"] == os.path.basename(folder)})
                session.write(folder, doc, durable=isinstance(self.store, Folder))
                if doc["changed"] or os.path.basename(folder) in waiting:
                    kind = "news"
                elif os.path.basename(folder) in over:
                    kind = kind or "over"
            for name in ("digest.txt", "changes.json") if told else ():
                with open(os.path.join(results, "page", name)) as fh:
                    text = fh.read()
                with open(os.path.join(folder, name), "w") as fh:       # a folder may be published: without the bucket
                    text = text.replace(link, f"page/{self.name}.html") if link else text
                    fh.write(text.replace(file, typed(os.path.join(folder, "changes.json"))))
        # The digest compares numbers. A Mac that fell back to the pin can have every number.
        if told and fallback:
            for folder in [os.path.join(results, "page"), *(f for f in folders if settings.THIS_MAC in os.path.basename(f))]:
                with open(os.path.join(folder, "digest.txt"), "a") as fh:
                    fh.write(fallback + "\n")
        return kind

    def next_session(self):
        """The day from which the next weekly run may measure, "" where no weekly run has begun (--first alone)."""
        weeks = [claim["epoch"] for claim in self.runs.values() if claim["kind"] == "week"]
        return session.iso(max(max(weeks) + self.s["days_between_runs"] * DAY, self.store.now()))[:10] if weeks else ""

    def page_link(self):
        """The page's address for a person with access to the bucket."""
        return f"https://storage.cloud.google.com/{self.store.bucket}/{self.store.at(f'page/{self.name}.html')}"

    def into_bucket(self, folders):
        """The folders, and what this start made: the table, the page, the short text with its data. page/<run>.* stays as it is;
        page/index.html, digest.txt and changes.json are the newest."""
        for folder in folders:
            packed = io.BytesIO()
            with tarfile.open(fileobj=packed, mode="w:gz") as tar:
                tar.add(folder, os.path.basename(folder), filter=archives.member)
            self.store.create(f"raw/{os.path.basename(folder)}.tar.gz", packed.getvalue(), "application/gzip")
        old = []
        for path in self.made:
            with open(os.path.join(self.s["results"], path), "rb") as fh:
                data = fh.read()
            folder, end = os.path.dirname(path), os.path.splitext(path)[1]
            self.store.create(f"{folder}/{self.name}{end}", data, KINDS[end])
            if folder == "page" and not self.store.replace(path, data, KINDS[end]):
                old.append(path)
        if old:
            self.less.append([False, f"This account may not write over a file in the bucket, so {', '.join(old)} there "
                                     f"{'is' if len(old) == 1 else 'are'} still of an earlier run. The right for it is storage.objects.delete."])
        if self.unmade:         # the reason may quote a speed, so the screen does not show it; and a hosted runner is gone after the job
            with open(os.path.join(self.s["results"], "log", f"{self.run}.txt"), "rb") as fh:
                self.store.create(f"log/{self.run}.txt", fh.read(), KINDS[".txt"])

    def hook(self, folder):
        """The command of the setting hook with a results folder, at most once: its mark in the store comes before the call."""
        name = os.path.basename(folder)
        if not self.s["hook"] or not write_doc(self.store, f"state/{self.run}/hook-{name}.json", {"path": name, "holder": self.lease.holder}):
            return
        file = os.path.join("log", f"{self.run}-hook-{name}.txt")
        if words := call(self.s, "hook", folder, file):
            self.unhooked.append(f"{name} ({words})")
            self.log(f"{name}: the command of the setting hook failed ({words}), its output is in {file}; the run counts all the same")

    def tell(self, name, path):
        self.untold = not tell(self.s, self.log, self.store, self.run, name, path) or self.untold

    def stopped(self):
        return self.store.size(f"state/{self.run}/stop.json") is not None

    def leave(self, device):
        """The answer for a device of a run that is only closed. What a computer of your own measured in time counts."""
        why = cloud.STOPPED if self.stopped() else cloud.LEFT
        folders = [os.path.dirname(p) for p in glob.glob(os.path.join(Context(self, device).folder("*"), "SESSION.json"))
                   if not os.path.dirname(p).endswith("-mac-look")]
        return {"state": "partial" if folders else "failed", "folders": folders, "line": f"{device}: {why}", "why": why, "open": False}

    def news(self, closed, answers, changed):
        """The file with the text for the command of the setting tell, or None. What there is to tell: a number changed, may have
        changed and waits for a second run, or is not there, the page could not be made, the run began late or did not end in its week, or it did
        without something it was asked for, every time. A change that did not come back is told too, and what nobody has to do anything about, in a
        file of another name: a file *-news-* ends the job of cloud-week.yml red."""
        extras = []
        began, lines, look = day(self.claim["epoch"]), [], self.claim["kind"] == "release"
        if self.claim.get("due") and self.claim["epoch"] - self.claim["due"] > LATE_S:
            lines.append(f"The run that was due on {day(self.claim['due'])} began on {began}.")
        if self.late:
            lines.append(f"The run of {began} did not end in {'36 hours' if look else 'its week'}.")
        less = self.without({d: answers[d] for d in closed})
        lines += [words for words, needs in less.items() if needs]
        before = max((c["epoch"] for c in self.runs.values() if c["epoch"] < self.claim["epoch"] and c["kind"] != "release"), default=None)
        if self.cloud and before and not self.own_price and not look and any(       # a look has a limit of its own
                before < at <= self.claim["epoch"] for at in (settings.NEXT_FROM - MONTH, settings.NEXT_FROM)):
            advice = (f"With both second jobs, set dollars_per_week to {json.dumps(settings.NEXT_LIMITS)}." if "aside" in self.claim else
                      f"For the same rows, dollars_per_week has to be about {self.cloud.limit * settings.NEXT_PRICE / settings.PRICE:.0f}.")
            lines.append(f"From {day(settings.NEXT_FROM)} 2027 on, this program counts {settings.NEXT_PRICE:g} dollars for a minute on a cloud phone, as Google's "
                         f"price list says, and not {settings.PRICE:g}. The limit of {self.cloud.limit:g} dollars stays and pays for fewer models then. "
                         f"{advice}")
        none = [f"{d} ({answers[d].get('why') or 'no reason given'})" for d in closed if answers[d]["state"] == "failed"]
        if none and not self.stopped():
            lines.append(f"The run of {began} has no number from {', '.join(none)}.")
        for device in () if self.stopped() else (d for d in closed if answers[d]["state"] != "failed"):
            if lost := answers[device].get("lost"):
                lines.append(f"The run of {began} is not complete on {device}: {'; '.join(lost)}.")
            *no_longer, silent, extra = self.no_more(device, answers[device])
            if extra:
                extras.append(f"{device} gave no number for an older version that was to run once more beside a release: {'; '.join(extra)}.")
            for what, rows in zip(("what had one before", "what is new in the list", "what the limit leaves out week after week"), no_longer):
                if rows:
                    lines.append(f"{device} gave no number for {what}: {'; '.join(rows)}.")
            if silent:
                tags = " and ".join(f"{runtime} {tag}" for runtime, tag in self.claim["releases"].items())
                lines.append(f"No answer from this look at {tags} on {device} for {'; '.join(silent)}: the pinned version gave no speed there.")
        if self.unmade:
            what = " and ".join(f"{name} ({why})" for name, why in self.unmade.items())
            lines.append(f"The run of {began} has its records, but {what} could not be made.")
        if self.unhooked:
            lines.append(f"The command of the setting hook failed for {', '.join(self.unhooked)}. It gets a folder once: this one is for you to repeat.")
        kind = "news" if lines or changed == "news" else "over"
        lines += extras
        quiet = {words for d in closed for words in answers[d].get("said_before", ())}
        lines += [words for words, needs in less.items() if not needs and words not in quiet]
        if changed:
            with open(os.path.join(self.s["results"], "page", "digest.txt")) as fh:
                lines.append(fh.read().strip())
        if not lines:
            return None
        path = os.path.join(self.s["results"], "log", f"{self.run}-{kind}-{closed[0]}.txt")
        with open(path, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        return path

    def without(self, answers):
        """{what this run did without, a sentence each: must a person do something about it?}, those first."""
        out = {}
        for needs, words in [*self.less, *(one for answer in answers.values() for one in answer.get("less") or ())]:
            out[words] = needs or out.get(words, False)
        return dict(sorted(out.items(), key=lambda one: not one[1]))

    def no_more(self, device, answer):
        """The rows without a number that are news, in words with the reason: (those that had one in the device's run before this one, those
        that are there for the first time and were started, or could have been: the pinned build beside them has a number, those that the limit
        leaves out: in their second week, and then every fourth, and those of the pinned build in a first look at a release: without
        them the numbers of the new one say nothing, and a missed extra comparison, told just once)."""
        docs = {}
        for path in glob.glob(os.path.join(self.s["results"], "raw", f"*-{campaign(self.series, device)}-*", "SESSION.json")):
            with open(path) as fh:
                doc = json.load(fh)
                if "look" not in doc:
                    docs[os.path.dirname(path)] = doc
        now = {folder: docs[folder] for folder in answer["folders"] if folder in docs}
        if not now:
            return [], [], [], [], []
        began = min(doc["started"] for doc in now.values())
        earlier = {folder: doc for folder, doc in docs.items() if doc["device"] == device and doc["started"] < began
                   and os.path.isfile(os.path.join(folder, "list.cells"))}
        runs = list(dict.fromkeys(doc["run"] for doc in sorted(earlier.values(), key=lambda doc: doc["started"])))
        last = runs[-1] if runs else None
        # a run on a computer of your own can have a folder for each of several nights
        had, has = with_number({folder: doc for folder, doc in earlier.items() if doc["run"] == last}), with_number(now)
        before = with_number({folder: doc for folder, doc in earlier.items() if doc["run"] in runs[-2:-1]})
        times = sorted(cloud.when(doc["started"]) for doc in earlier.values())
        fourth = times and int((cloud.when(began) - times[0] + SLACK) // MONTH) > int((times[-1] - times[0] + SLACK) // MONTH)
        lately = with_number({folder: doc for folder, doc in earlier.items() if cloud.when(began) - cloud.when(doc["started"]) < MONTH + SLACK})
        started = {row for doc in now.values() for job in doc.get("jobs", ()) for row in job.get("rows", ())}
        gone, new, left, silent, extra = [], [], [], [], []
        again = {key for doc in now.values() for key in (doc.get("again") or {}).items()}
        told = [*answer.get("lost", ()), *(words for _, words in answer.get("less") or ())]
        for row, why in {r["row"]: r["reason"] for doc in now.values() for r in doc["rows_without_number"]}.items():
            what, build = key = same_row(row)
            # measured in another of its nights, told already, or left out of a look on purpose
            if has.get(key) or any(why in words for words in told) or why in first_look.LEFT_OUT:
                continue
            if key in again:
                if key not in had:
                    extra.append((row, why))
                continue
            if own := [b.removeprefix("own-").rpartition("-")[0] for w, b in has if w == what and b.startswith("own-") and has[w, b]] if not build else []:
                why += f", so nothing stands beside your build {' and '.join(own)}"
            if self.claim["kind"] == "release" and not build and not why.startswith("over the limit"):      # that one cost nothing
                silent.append((row, why))
            elif had.get(key):
                gone.append((row, why))
            elif key not in had and why != session.NO_PYTHON_MLX and "exclude" not in release.options(row) and (
                    row in started or had.get((what, "")) or has.get((what, ""))):
                new.append((row, LATER.sub(limit_in_words, why)))
            elif why.startswith("over the limit") and (fourth and not lately.get(key) or
                                                       key in had and key not in before and why.endswith("by the estimate")):
                left.append((row, why))
        # a list of one's own changes by one's own hand, and what an older list lacks is told with its reason; two looks can be of two runtimes
        if self.claim["kind"] != "release" and release.ours(settings.list_of(self.s, device)) and MODELS not in self.older.get(device, {}):
            here, later = {release.label_of(what) for what, _ in has}, {name for doc in now.values() for name in doc["list"].get("later", ())}
            for (what, build), number in had.items():
                if number and not build and (name := release.label_of(what)) not in here:
                    if name in later and name in self.claim.get("skipped_models", {}).get(device, ()):
                        continue  # the week deliberately asks for fewer models and says so
                    gone.append((what, f"it is no longer one of the first {settings.models_of(self.s, device)} models of the list" if name in later
                                 else "it is no longer in the list"))
        return tuple(in_words(rows, has) for rows in (gone, new, left, silent, extra))

    def failures(self, device, names, answer):
        """Keep the failures with this device until the week ends. Repeat a first alert in week two and every four weeks from week one."""
        rows = [m for m in self.failed_runs if m["sitting"] in names]
        if not rows:
            return False
        previous = next((r for r, c in reversed(self.runs.items()) if c["kind"] == "week" and device in c["devices"]
                         and c["epoch"] < self.claim["epoch"]), None) if self.claim["kind"] == "week" else None
        before = (read_doc(self.store, f"state/{previous}/device-{device}.json") or {}).get("crashes", {}) if previous else {}
        now, remind = self.claim["epoch"], False
        for m in rows:
            name = f"{m['runtime']} {m['version']} with {m['model']} on the {m['device_name']}, {m['processor'] or 'processor not recorded'}"
            codes = ", ".join(map(str, m["exit_codes"]))
            words = f"{m['failed']} of {m['runs']} runs of {name} failed" + (f" (exit code {codes})" if codes else "")
            answer.setdefault("failures", []).append(words)
            key = f"{name} {m['task']}"
            if m["tell"] or key in before:
                since = answer.setdefault("crashes", {})[key] = before.get(key, now)
                if key in before:
                    last = self.runs[previous]["epoch"]
                    remind |= last == since or (now - since + SLACK) // MONTH > (last - since + SLACK) // MONTH
        return remind

    def stuck(self, words):
        """A run that does not get on: told once, from its second day on. On the first the next call may heal it."""
        if self.store.now() - self.claim["epoch"] > DAY - SLACK:
            path = os.path.join(self.s["results"], "log", f"{self.run}-stuck.txt")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write(f"The run of {day(self.claim['epoch'])} is not finished: {self.log.clean(words)}. Every call tries again until its week is over; "
                         "./bench cloud-week --stop ends it.\n")
            self.tell(STUCK, path)

    def waits(self, text, goes_on):
        """What keeps a computer of your own busy, and whether the run goes on beside it: each told once a run, and when that fails not
        again, for it may be over by then."""
        name = GOES_ON if goes_on else WAITS
        path = os.path.join(self.s["results"], "log", f"{self.run}-{name}.txt")
        with open(path, "w") as fh:
            fh.write(f"The run of {day(self.claim['epoch'])}: {text}\n")
        tell(self.s, self.log, self.store, self.run, name, path)

    # ------------------------------------------------------------ the whole run
    def go(self):
        self.fetch_earlier()
        if isinstance(self.store, Folder):
            self.driver(settings.THIS_MAC).repair_sessions(os.path.join(self.s["results"], "raw"), self.log)
        if self.claim.get("omitted"):
            self.log(self.claim["omitted"])
        answers = {}
        for device in self.claim["devices"]:
            answers[device] = read_doc(self.store, f"state/{self.run}/device-{device}.json")
        new = [d for d, a in answers.items() if a is None]
        if self.late or self.stopped():     # nothing new: what was handed in is fetched, the rest is left out
            answers.update({d: self.leave(d) for d in new if not settings.in_cloud(d) or
                            self.store.size(f"state/{self.run}/plan-{d}.json") is None})
        answers.update(self.measure([d for d in new if answers[d] is None]))
        closed = [d for d in new if not answers[d]["open"]]
        folders = [f for d in closed for f in answers[d]["folders"]]
        for device in closed:       # kept with the device's answer: the run may end at a later start, where these folders are not
            answers[device]["rows"] = rows_with_number(answers[device]["folders"])
        changed = any(answers[d]["folders"] for d in new) and self.pages(folders)
        for device in closed:       # kept with the device's answer: the run may end at a later start
            names = {os.path.basename(f) for f in answers[device]["folders"]}
            if self.failures(device, names, answers[device]):
                changed = "news"
            if worse := [[c["direction"], fallen(c)] for c in self.worse if c["now"]["sitting"] in names]:
                answers[device]["worse"] = worse
        if self.s["cloud"]:
            self.into_bucket(folders)
        for device in closed:
            for folder in answers[device]["folders"] if answers[device]["state"] != "failed" else []:
                self.hook(folder)       # a run of several nights has several
        if closed and (news := self.news(closed, answers, changed)):
            self.tell(closed[0], news)
        for device in closed:
            write_doc(self.store, f"state/{self.run}/device-{device}.json",
                      {**answers[device], "folders": [os.path.basename(f) for f in answers[device]["folders"]],
                       "beside": still_beside(self.claim.get("newer") or {}, device, self.s["results"], answers[device]["folders"])})
        code, line = self.end(answers)
        return (code or 1, f"{line}; the command of the setting hook failed for {', '.join(self.unhooked)}") if self.unhooked else (code, line)

    def run_line(self, answers, code, stopped):
        """The line of a run that is over: the day in UTC, the kinds of machine, who started it, how it ended, how many rows have a
        number. Fixed words and a count: no name, speed or price. runs.tsv of the results folder gets it, and the bucket, from which the
        morning check takes it (scripts/week_news.py). scripts/run_lines.py has the form."""
        kinds = {"cloud phone" if settings.in_cloud(d) else "phone" if d == settings.THIS_PHONE else "Mac" for d in self.claim["devices"]}
        try:
            person = stopped or self.store.size(f"state/{self.run}/by-hand") is not None
            line = "\t".join([time.strftime("%Y-%m-%d", time.gmtime(self.store.now())),
                              ", ".join(k for k in ("cloud phone", "Mac", "phone") if k in kinds), "person" if person else "schedule",
                              "stopped: by hand" if stopped else f"stopped: {WORDS[code]}" if code else WORDS[0],
                              str(sum(a.get("rows", 0) for a in answers.values()))])
            self.store.create(f"state/{self.run}/line.tsv", f"{line}\n".encode())
            path = os.path.join(self.s["results"], "runs.tsv")
            with open(path, "a") as fh:
                head = "" if fh.tell() else f"{RUN_HEAD}\n"
                fh.write(f"{head}{line}\n")
        except (StoreError, OSError) as exc:
            self.log(f"the line of this run for runs.tsv was not written ({type(exc).__name__}); nothing else of the run changes by that")

    def end(self, answers):
        """(exit code, the last line)"""
        pending = [a for a in answers.values() if a["open"]]
        if pending:
            if any("open_rows" not in a for a in pending):  # an attached phone is needed to choose its rows
                return 0, f"run {self.run} goes on at the next call"
            rows = sum(a["open_rows"] for a in pending)
            return 0, f"open: {rows} rows, the next call goes on"
        states = {a["state"] for a in answers.values()}
        paid = f"; {self.cloud.minutes:.1f} minutes, {self.cloud.paid:.2f} of {self.cloud.limit:g} dollars" if self.cloud else ""
        page = f"; not made: {', '.join(self.unmade)}" if self.unmade else ""
        if "page/index.html" in self.made:      # a hosted runner is gone after the job: there, the page and the text in the bucket
            there = self.page_link() if self.cloud and os.environ.get("CI") else os.path.relpath(os.path.join(self.s["results"], "page/index.html"))
            text = f"{there.removesuffix('.html')}.txt" if "://" in there else os.path.join(os.path.dirname(there), "digest.txt")
            page += f"; page: {self.s['page_url'] or there}" + (f"; text: {text}" if "page/digest.txt" in self.made else "")
        cut, over = (any(a.get(key) for a in answers.values()) for key in ("cut", "over"))     # jobs, models before the plan
        numbers, less = states != {"failed"}, self.without(answers)
        code = (3 if cut else 4) if not numbers else 1 if states != {"complete"} or self.unmade or any(less.values()) else 3 if cut or over else 0
        stopped = self.stopped()
        newer, there = self.claim.get("newer") or {}, [read_doc(self.store, f"state/{self.run}/device-{d}.json") for d in self.claim["devices"]]
        write_doc(self.store, f"state/{self.run}/end.json", {"code": code, "numbers": numbers, "stopped": stopped,
                                                             "alone": {name: tag for name, tag in newer.items()
                                                                       if not any(name in doc.get("beside", newer) for doc in there)},
                                                             "ended": round(self.store.now()),
                                                             "dollars": self.cloud.spent() if self.cloud else 0,
                                                             "moved": {d: a["moved"] for d, a in answers.items() if a.get("moved")},
                                                             "states": {d: a["state"] for d, a in answers.items()}})
        self.run_line(answers, code, stopped)
        failures = [words for a in answers.values() for words in a.get("failures", ())]
        for words in [*failures, *less]:
            self.log(words)
        missing = [] if stopped or code not in (1, 4) else [*missing_of(answers), *(words for words, needs in less.items() if needs)]
        less = failures + [words for words in less if words not in missing]
        worse = {words: direction for a in answers.values() for direction, words in a.get("worse", ())}
        ended = [("stopped" if stopped else WORDS[code]) + (f": {in_short(missing)}" if missing else "")] if code or stopped or worse or not less else []
        if worse:       # said beside "complete", for a start by hand or by cron has nothing else that says it
            first, more = next(iter(worse)), len(worse) - 1
            ended.append(f"{len(worse)} number{'s are' if more else ' is'} {'slower' if set(worse.values()) == {'slower'} else 'worse'} "
                         f"than before: {first}" + (f" (and {more} more, see the text)" if more else ""))
        fell = {}
        for words, names in (one for a in answers.values() for one in (a.get("fell") or {}).items()):
            fell.setdefault(words, []).extend(names)
        ended += [f"over the limit, {words}: {', '.join(names)}" for words, names in fell.items()]
        ended += [f"less than was asked: {in_short(less)}"] if less else []
        return code, f"run {self.run}: {'; '.join(ended)}{paid}{page}{session.bench_age(self.store.now())}"


def fallen(c):
    """A number that got worse (a cell of changes.json), in words and without the number: the last line may stand in a public log."""
    what = {"decode_tps": "decode speed", "prefill_tps": "prompt speed", "mem_peak_mb": "memory"}.get(c["metric"], "a number")
    return f"{what} of {c['runtime']} {c['now']['version']} with {c['model']} on the {c['device_name']}, {c['processor']}"


def missing_of(answers):
    """What the devices have no number for or could not have, a few words each."""
    out = []
    for device, answer in answers.items():
        if answer["state"] == "failed":
            out.append(f"{device}: {answer.get('why') or 'no number'}")
        else:
            rows = answer.get("silent")
            out += [words if words.startswith(device) else f"{device}: {words}" for words in
                    [*(answer.get("lost") or []), *([f"{rows} row{'s' * (rows > 1)} ran and gave no number"] if rows else [])]]
    return out


def in_short(words):
    """The first of these, of a sentence without what to do about it, and how many more there are: they stand above in the log."""
    first = words[0].split(". ")[0].rstrip(".") if words[0].endswith(".") else words[0]
    return first + (f" (and {len(words) - 1} more, see above)" if len(words) > 1 else "")


def check_lists(s, first=False):
    """Every list is read before anything is paid. A row whose first word is misspelled would be no row of any device, and nobody told."""
    for path in dict.fromkeys(settings.list_of(s, device, first) for device in s["devices"]):
        if errors := {error.partition(": ")[0]: error for error in release.validate_file(path)[0][::-1]}:       # of each line the first: it brings others
            raise SystemExit("; ".join([*errors.values()][::-1]).replace(os.path.dirname(path) + os.sep, ""))


def call(s, key, path, file):
    """The command of a setting with one path. Keep its output in file. Return "" or why it failed."""
    try:
        with open(os.path.join(s["results"], file), "w") as fh:
            code = subprocess.run([*shlex.split(s[key]), path], stdout=fh, stderr=subprocess.STDOUT, cwd=s["folder"],
                                  timeout=ALIVE_S if key == "alive" else CALL_S).returncode
        return f"exit code {code}" if code else ""
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return type(exc).__name__


def outcome(code):
    return {0: "complete", 1: "partial", 3: "limit", 4: "failed"}.get(code, "error")


def alive(s, log, state, runs):
    """One line per scheduled start. The results disk may be away, and the command must never change the result."""
    try:
        until = None
        if runs and all(c["end"] for c in runs.values()):
            until = week_due(s, runs)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "alive.txt")
            with open(path, "w") as fh:
                fh.write(f"{session.iso(time.time())} {state} {session.iso(until) if until else '-'}\n")
            why = call(s, "alive", path, os.path.join(folder, "output"))
    except Exception as exc:  # noqa: BLE001 - even a broken command leaves the week as it was
        why = type(exc).__name__
    if why:
        log(f"the command of the setting alive failed ({why})")


def tries(store, run):
    """{the name of a text for the setting tell: (its last try, does it have to go out again)}. A start can die during the call: a try
    of which nothing says how it ended counts as failed when the time of the command is long over. So a text may go out twice,
    and none is lost."""
    found, out = {}, {}
    for path, _ in store.list(f"state/{run}/tell/"):
        name, n, end = os.path.basename(path).split(".", 2)
        ends = found.setdefault(name, {}).setdefault(int(n), [])
        if not isinstance(store, Folder) or read_doc(store, path) is not None:
            ends.append(end)
    for name, numbers in found.items():
        n, ends = max(numbers.items())
        if isinstance(store, Folder) and "json" not in ends:
            out[name] = n, "sent.json" not in ends
        else:
            out[name] = n, "failed.json" in ends or "sent.json" not in ends and (
                read_doc(store, f"state/{run}/tell/{name}.{n}.json")["at"] + 2 * CALL_S < store.now())
    return out


def tell(s, log, store, run, name, path):
    """The text in this file to the command of the setting tell -> False when it did not go out. Every try has a number, and its text
    lies in the store before the call: of two starts one sends it, and a later start can send it again, on another computer too."""
    if not s["tell"]:
        return True
    before, again = tries(store, run).get(name, (0, True))
    this = f"state/{run}/tell/{name}.{before + 1}"
    with open(path) as fh:
        text = fh.read()
    if not again or not write_doc(store, f"{this}.json", {"text": text, "at": round(store.now()), "holder": uuid.uuid4().hex}):
        return True
    file = os.path.join("log", f"{run}-tell-{name}.txt")
    words = call(s, "tell", path, file)
    write_doc(store, f"{this}.{'failed' if words else 'sent'}.json", {"why": words})
    if words:
        log(f"{name}: the command of the setting tell failed ({words}), its output is in {file}")
    elif before:
        log(f"{name}: the text of run {run} for the setting tell went out late, at try {before + 1}")
    return not words


def unsent(store):
    """The runs with a text for the setting tell of which the last try does not say that it went out, however long ago that was:
    known_runs() reaches back two weeks."""
    last, sent = {}, set()
    for path, _ in store.list("state/"):
        if found := re.search(r"([^/]+)/tell/([^./]+)\.(\d+)\.(.+)$", path):
            run, name, number, end = found.groups()
            last[run, name] = max(int(number), last.get((run, name), 0))
            if end == "sent.json" and (not isinstance(store, Folder) or read_doc(store, path) is not None):
                sent.add((run, name, int(number)))
    return {run for (run, name), number in last.items() if (run, name, number) not in sent and name not in OF_THAT_TIME}


def tell_again(s, log, store, runs):
    """The texts of these runs that did not go out at an earlier start, once more -> False when one still does not. Then those of older
    runs, the newest first, up to the first that does not go out: one that the chat never takes must not end every start with exit code 1,
    and a command that is broken is not asked for every text since. That a run is not finished is not sent from here: it may be over by
    now, and the start that still finds it open says so (Week.stuck). Nor is what kept a Mac busy at that time."""
    def once(run):
        """For each text of this run that has to go out again: did it?"""
        for name, (n, again) in tries(store, run).items():
            if again and name not in OF_THAT_TIME:
                note = f"state/{run}/tell/{name}.{n}.json"
                local = isinstance(store, Folder)
                doc = read_doc(store, note) if local else None
                if local and doc is None:
                    continue
                path = os.path.join(s["results"], "log", f"{run}-again-{name}.txt")
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as fh:
                    fh.write((doc if local else read_doc(store, note))["text"])
                yield tell(s, log, store, run, name, path)

    if not s["tell"]:
        return True
    older = sorted(unsent(store) - set(runs), key=lambda run: (run.isdigit(), run), reverse=True)
    good = all([sent for run in runs for sent in once(run)])
    all(sent for run in older for sent in once(run))      # all() stops at the first that did not go out
    return good


def limit_in_words(found):
    """The same words for every model that a limit of the week leaves out. With the size of each, the first week of a Mac names a dozen reasons."""
    return f"over the limit of {found[2]} {'hours' if found[1] == 'minutes' else found[1]} a week"


def in_words(rows, has):
    """[(row, why it has no number)] as words. A model that has none at all, or none with a new version, is one name and not a dozen rows:
    a chat takes no longer text. has = with_number() of the run."""
    job_of = lambda row: release.options(row).get("turns") or release.label_of(row)  # noqa: E731
    ran = {(job_of(what), build) for (what, build), number in has.items() if number}
    models, reasons, out = {}, {}, []
    for row, why in rows:
        one = job_of(row), same_row(row)[1]
        models.setdefault(one, []).append(row)
        reasons.setdefault(one, set()).add(why)
    whole = {}
    for (name, build), of in models.items():
        if len(of) > 1 and (name, build) not in ran and len(reasons[name, build]) == 1:
            whole.setdefault((build and f" with {of[0].split()[1]} {build}", *reasons[name, build]), []).append(name)
            continue
        for row in of:
            words = [w for w in row.split()[1:] if "=" not in w or w.startswith("backend=")]
            out.append(f"{' '.join([words[0], *filter(None, [build]), *words[1:]])} ({dict(rows)[row]})")
    return [*out, *(f"all rows of {', '.join(names)}{build} ({why})" for (build, why), names in whole.items())]


def by_schedule():
    """Did a timer make this start? GitHub says so itself, a schedule of this computer by its mark. Every other start is a person's, also a
    job of the schedule that somebody ran again: GitHub keeps the event then and counts the attempt."""
    if event := os.environ.get("GITHUB_EVENT_NAME"):
        return event == "schedule" and os.environ.get("GITHUB_RUN_ATTEMPT", "1") == "1"
    return os.environ.get(SCHEDULED) == "1"


def rows_with_number(folders):
    """How many rows of the lists of these sessions have a number."""
    docs = {}
    for folder in folders:
        with contextlib.suppress(OSError, ValueError), open(os.path.join(folder, "SESSION.json")) as fh:
            doc = json.load(fh)
            if "rows_without_number" in doc:
                docs[folder] = doc
    return sum(with_number(docs).values())


def with_number(docs):
    """{same_row of each row in the lists of these sessions: one of them has a number for it}. docs = {folder: its SESSION.json}"""
    out = {}
    for folder, doc in docs.items():
        none, path = {same_row(r["row"]) for r in doc["rows_without_number"]}, os.path.join(folder, "list.cells")
        with open(path if os.path.isfile(path) else os.devnull) as fh:
            for row in fh.read().splitlines():
                out[same_row(row)] = out.get(same_row(row), False) or same_row(row) not in none
    return out


def measured_beside(results, device):
    """{(same_row, a build)} of the rows that need the pinned build beside this one no longer: this device has a number from both in one
    run, and in a second run on another night, which decides what the first left open (changed.py). On an iPhone each of the two was first
    once by then: they change places from run to run, on an Android phone within a run. A run whose pair does not count decides nothing
    (Week.pages; a row that asks for fewer starts than a pair needs never has one that does), but after MOST_NIGHTS it is over."""
    seen, refused = {}, {}
    for path in glob.glob(os.path.join(results, "raw", f"*-{campaign('*', device)}-*", "SESSION.json")):
        with open(path) as fh:
            doc = json.load(fh)
        if device == settings.THIS_MAC and "look" in doc:
            continue
        has = with_number({os.path.dirname(path): doc}) if doc["device"] == device else {}
        if device == settings.THIS_MAC:
            for job in doc.get("jobs", ()):
                for line in job.get("launches", ()):
                    if "refusal" in line:
                        refused.setdefault(same_row(line["row"]), []).append((doc["started"], line["refusal"]))
        void = {same_row(row) for row in doc.get("pairs_not_counted") or () if int(release.options(row).get("runs", 3)) >= changed.MIN_RUNS}
        place = {same_row(row): n for n, row in enumerate(row for job in doc.get("jobs", ()) for row in job.get("rows", ()))}
        for (what, build), number in has.items():
            if build and number and has.get((what, "")):
                seen.setdefault((what, build), []).append(
                    (doc["started"], place.get((what, build), 0) < place.get((what, ""), 0), (what, build) not in void))
    orders = 2 if settings.kind_of(device) == "iphone" else 1

    def nights(runs):
        return len(set(changed.nights([start for start, _, _ in runs])))

    def over(runs):
        good = [run for run in runs if run[2]]
        return nights(good) > 1 and len({first for _, first, _ in good}) >= orders or nights(runs) >= MOST_NIGHTS
    def hopeless(tries):
        """Two nights with programs that measure differently, or MOST_NIGHTS without a pair for any reason: the whole Mac would stay on the old one."""
        unlike = [start for start, why in tries if why in UNLIKE]
        return len(set(changed.nights(unlike))) > 1 or len(set(changed.nights([start for start, _ in tries]))) >= MOST_NIGHTS
    return {key for key, runs in seen.items() if over(runs)} | {key for key, tries in refused.items() if hopeless(tries)}


def alone_again(results, series, device):
    """{same_row: the older version} of the rows in which a release that had been slower ran alone in the last run of this series on this device,
    and read the old speed again, as the short text of that run says. Only a run with both settles it, so the older one runs beside it once more."""
    runs = []
    for path in glob.glob(os.path.join(results, "raw", f"*-cloud-{series}-{device}-*", "SESSION.json")):
        with open(path) as fh:
            doc = json.load(fh)
        runs += [(doc["started"], os.path.dirname(path))] if doc["device"] == device else []
    folder = max(runs, default=("", ""))[1]
    path = os.path.join(folder, "changes.json")
    if not folder or not os.path.isfile(path):
        return {}
    with open(path) as fh:
        found = json.load(fh).get("back_alone") or []
    return {same_row(c["row"])[0]: c["before"]["engine"] for c in found if c["row"] and c["now"]["sitting"] == os.path.basename(folder)}


def still_beside(newer, device, results, folders):
    """The newer releases, by their names in newer, that this phone has to run beside the pinned one once more: in these folders of its last
    run a row has a number from the pinned build, and is not in measured_beside(). Without a number in them: all."""
    docs = {}
    for folder in folders:
        with open(os.path.join(folder, "SESSION.json")) as fh:
            docs[folder] = json.load(fh)
    has, both = with_number(docs), measured_beside(results, device)
    waits = [build for what, build in has if build and has.get((what, "")) and (what, build) not in both]
    return [name for name, tag in newer.items() if device != settings.THIS_MAC and (name == "iphone") == (settings.kind_of(device) == "iphone")
            and (not any(has.values()) or any(build.startswith(tag) for build in waits))]


def in_order(parts):
    """The jobs of all phones by model, then by phone, then as listed, and the second jobs of models behind all of them: a limit that is
    reached takes these first, then the last model of the last phone. parts = {phone: its jobs}."""
    models = list(dict.fromkeys(release.model_of(part["rows"]) for jobs in parts.values() for part in jobs))
    return sorted((part for jobs in parts.values() for part in jobs),
                  key=lambda part: (release.is_second(part["rows"][0]), models.index(release.model_of(part["rows"]))))


# ---------------------------------------------------------------- which run
def known_runs(store, s):
    """{run: its claim and its end}, oldest first: as far back as a week's money and the next date need."""
    since, runs = store.now() - (max(7, s["days_between_runs"]) + 1) * DAY, {}
    for run in sorted((n for n in store.folders("state/") if re.fullmatch(r"\d{4}|f[0-9a-f]{6}", n)), reverse=True):
        claim = read_doc(store, f"state/{run}/claim.json")
        if isinstance(store, Folder) and not claim:
            # A damaged claim still owns its number. The sessions remain in raw/.
            if store.damaged(f"state/{run}/claim.json"):
                end = f"state/{run}/end.json"
                if read_doc(store, end) is None:
                    write_doc(store, end, {"code": 0, "numbers": False, "ended": round(store.now()),
                                          "reason": "the run's claim was unreadable"})
        if claim:
            runs[run] = {**claim, "end": read_doc(store, f"state/{run}/end.json")}
            if run.isdigit() and claim["epoch"] < since:
                break
    return dict(sorted(runs.items(), key=lambda one: one[1]["epoch"]))


def lifetime(s, claim):
    """So many seconds after its begin a run is over: nothing more is handed in or measured for it. A look is over before the
    week that comes after it (choose)."""
    return LOOK_S if claim["kind"] == "release" else max(s["days_between_runs"] * DAY - SLACK, DAY)


def day(seconds):
    return time.strftime("%-d %B", time.gmtime(seconds))


def paid_part_open(store, run, claim):
    return any(settings.in_cloud(d) and store.size(f"state/{run}/device-{d}.json") is None
               for d in claim["devices"])


def new_releases(s, index):
    """{runtime: its release above the pinned one}: a run measures it beside the pinned one and has a limit of its own, until it runs alone. The
    iPhone's apps are published by themselves: under "iphone" stands a LiteRT-LM release above the one that its rows run."""
    if not s["new_releases"]:
        return {}
    found = release.newer(index, run_cell.load_pins())
    if any(settings.kind_of(d) == "iphone" for d in s["devices"]) and (app := importlib.import_module(DRIVERS["iphone"]).newer_app(index)):
        found["iphone"] = app
    return found


def next_week(s, runs):
    """The last week, whether to try it again, and the wait from its start. Both kinds of look give way to it."""
    # a run without a number does not use up the week, but it is tried again twice only; one a person stopped uses it up
    weeks = [c for c in runs.values() if c["kind"] == "week"]
    empty = list(itertools.takewhile(lambda c: c["end"] and not c["end"]["numbers"] and not c["end"].get("stopped"), reversed(weeks)))
    done, again = weeks[-1] if weeks else None, 0 < len(empty) <= MORE_TRIES
    wait = AGAIN_S if again else s["days_between_runs"] * DAY - SLACK
    return done, again, wait


def choose(store, s, runs, index, first=None):
    """The run to work on: (run, claim), or (None, why there is nothing to do). A run that may still have jobs in the
    cloud comes first, so only one run at a time spends money. first = the phone of --first."""
    now, at_night = store.now(), None
    for run, claim in runs.items():
        if claim["end"]:
            continue
        if claim["devices"] == [settings.THIS_PHONE] and claim["kind"] == ("first" if first else "week") and first in (None, settings.THIS_PHONE):
            return run, claim
        if not paid_part_open(store, run, claim) and now - claim["epoch"] <= lifetime(s, claim):
            at_night = run
        elif first and claim["devices"] != [first]:
            return None, f"run {run} is not finished: ./bench cloud-week goes on with it, --stop ends it"
        else:
            return run, claim

    def begin(kind, given, run=None, due=None):
        check_lists(given, kind == "first")
        if any(map(settings.in_cloud, given["devices"])):
            cloud.may_start(s["project"])
        numbered = set(runs)
        if isinstance(store, Folder):
            numbered.update(r for r in store.folders("state/") if store.damaged(f"state/{r}/claim.json"))
        run = run or f"{int(max((r for r in numbered if r.isdigit()), default='0')) + 1:04d}"
        claim = {"kind": kind, "started": session.iso(now), "epoch": round(now), "nonce": uuid.uuid4().hex,
                 "devices": given["devices"], "lists": given["lists"], "due": due and round(due),
                 "limit": settings.limit_of(given, bool(releases)), "releases": given.get("releases", releases), "newer": newer,
                 "only": given.get("only"), **release.week_list(given, kind, releases)}
        if given["engines"] and (words := no_room(given, store, run, claim, runs, index)):
            raise SystemExit(words)
        if not write_doc(store, f"state/{run}/claim.json", claim):
            return None, f"another start has just begun run {run}"
        runs[run] = {**claim, "end": None}
        return run, runs[run]

    newer = {} if first else new_releases(s, index)
    alone = next((c["end"].get("alone") or {} for c in reversed(list(runs.values())) if c["kind"] == "week" and c["end"]), {})
    releases = {name: tag for name, tag in newer.items() if alone.get(name) != tag}
    if first:
        done = next((c for c in reversed(list(runs.values())) if c["kind"] == "first" and c["devices"] == [first]), None)
        if done and now - done["epoch"] < FIRST_S and (done["end"] or {}).get("numbers"):
            return None, f"nothing to do: {first} has its first result, begun {done['started']}"
        return begin("first", {**s, "devices": [first]})
    done, again, wait = next_week(s, runs)
    if done is None or now - done["epoch"] >= wait:
        return begin("week", s, due=None if again or not done else done["epoch"] + s["days_between_runs"] * DAY)
    # not in the last 36 hours before the week, which carries the release itself: a look that is still open when the week is due
    # would keep it from beginning, and after 36 hours the next start closes a look (lifetime)
    look = first_look.due(s, releases, runs, now) if done["epoch"] + wait - now > LOOK_S else None
    if look:
        return begin("release", look["settings"], look["run"])
    if at_night:
        return at_night, runs[at_night]
    return None, f"nothing due: the next run may begin {session.iso(done['epoch'] + wait)}"


def week_due(s, runs):
    """The first start that belongs to the week. Zero leaves no time for a look."""
    done, _, wait = next_week(s, runs)
    return done["epoch"] + wait if done and done["end"] else 0


def remember_week(s, runs):
    """The week of a phone lives in a bucket. Keep its next start here for --dry-run and --fetch without sign-in."""
    if s["cloud"] and s.get("mac_first_look"):
        import mac_look
        path = mac_look.state(s) / "week.json"
        with contextlib.suppress(OSError):    # a preview must not hold up the week
            path.parent.mkdir(parents=True, exist_ok=True)
            mac_look.this_mac.write_json(path, {"due": week_due(s, runs)})


def mac_look(s, log, index, runs=None, manual=None, dry_run=False, fetch=False):
    """No cloud claim, lease or purse for this Mac. The week and the paid jobs have first call on a start."""
    if not s.get("mac_first_look"):
        if manual:
            raise ValueError("--release needs first_look and new_releases on this Mac")
        return None
    if settings.THIS_MAC not in s["devices"]:
        raise ValueError("--release needs this-mac in devices")
    import mac_look as driver
    store = Folder(s["results"])
    if runs is None and s["cloud"]:
        runs = {}
        due = driver.mac_beside.read_json(driver.state(s) / "week.json", {}).get("due", 0)
    else:
        runs = known_runs(store, s) if runs is None else runs
        due = week_due(s, runs)
    now = store.now()
    room = due - now > LOOK_S
    claim = {"kind": "mac-look", "epoch": now, "started": session.iso(now), "devices": [settings.THIS_MAC],
             "lists": s["lists"], "limit": 0, "releases": {}}
    local = Week({**s, "cloud": False}, log, store, "mac-look", claim, None, runs, index, dry_run)
    try:
        return driver.run(local, Context, room, manual, fetch)
    except driver.this_mac.NotNow as exc:
        return 0, str(exc)


# ---------------------------------------------------------------- --dry-run and --fetch
def outside_a_run(s, log, store, devices, kind="week", dry_run=False):
    """The parts of a week without a run, as if one began now: what a plan and a download need."""
    index = release.index_for(s)
    newer = {} if kind == "first" else new_releases(s, index)
    beside = {name for device in devices for name in still_beside(newer, device, s["results"], [os.path.dirname(path) for path in sorted(
        glob.glob(os.path.join(s["results"], "raw", f"*-{campaign(s['name'], device)}-*", "SESSION.json")))[-1:]])}
    releases = {name: tag for name, tag in newer.items() if name in beside}
    claim = {"kind": kind, "started": session.iso(time.time()), "epoch": time.time(), "nonce": "", "devices": devices,
             "lists": s["lists"], "limit": settings.limit_of(s, bool(releases)), "releases": releases, "newer": newer,
             **release.week_list(s, kind, releases)}
    return Week(s, log, store, "0000", claim, None, {}, index, dry_run)


def within_the_limit(week, paid):
    """The form of each job that the limit leaves in, and their minutes."""
    forms = week.cloud.forms(in_order(paid))
    return forms, sum(job["minutes"] for job in forms if job)


def warm(job):
    """A job as long as it takes when every run on a CPU whose clock a lab holds down waits as long as it may (android/ddp/turns.py)."""
    small = job.get("pinned_only")
    return {**job, "minutes": job["minutes"] + job.get("wait_minutes", 0), **({"pinned_only": warm(small)} if small else {})}


def cut_of(week, paid):
    """(the jobs that the limit leaves out, those that it leaves without their new version)"""
    pairs = list(zip(in_order(paid), within_the_limit(week, paid)[0]))
    return [job["name"] for job, form in pairs if not form], [job["name"] for job, form in pairs if form and form is not job]


def without_a_job(money, jobs):
    """What to say when the limit leaves a build of the setting engines without any job, else "". Such a week drops new releases, and then whole
    models from the end of the list, so a build has its numbers from the first model on, or the money buys none of it: nothing is handed in then. The smallest limit is exact for a
    build that runs on the first model; for one that comes later, a higher limit can also plan more models before it."""
    spent, need, none = money.paid + sum(money.open.values()), 0, []
    left = [{*map(release.own_build, form["rows"])} if form else set() for form in money.forms(jobs, spent)]
    jobs = [job.get("pinned_only", job) for job in jobs]        # no new release takes the money of a build
    for build in dict.fromkeys(name for job in jobs for row in job["rows"] if (name := release.own_build(row))):
        if not any(build in names for names in left):
            none.append(build)
            before = spent
            for job in jobs:        # up to its first one: each has to fit when those before it took their estimated time
                need = max(need, before + money.most(job))
                before += job["minutes"] * money.price
                if build in map(release.own_build, job["rows"]):
                    break
    paid = f", {spent:.2f} dollars of it for what other runs of the last seven days cost" if spent else ""
    return none and (f"a limit of {money.limit:g} dollars leaves no job for your build {' and '.join(none)}; the smallest limit that is enough is "
                     f"{math.ceil(need * 100 - 1e-6) / 100:.2f} dollars (dollars_per_week){paid}") or ""


def no_room(s, store, run, claim, runs, index):
    """without_a_job() for a run that is about to begin, from the plan of its phones. It comes before the claim: with a higher limit the
    next start begins at once. What else is wrong with a phone or a list the run itself finds and tells."""
    silent = Log(s)
    silent.out, plans = io.StringIO(), {}
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        week = Week(s, silent, store, run, claim, None, runs, index, True)
        week.fetch_earlier()        # they say which rows need the pinned release beside a new one no longer
        for device in filter(settings.in_cloud, claim["devices"]):
            ctx = Context(week, device)
            ctx.patient = False
            with contextlib.suppress(ValueError, SystemExit):
                plans[device] = week.driver(device).plan(ctx)["parts"]
        return without_a_job(week.cloud, in_order(plans)) if plans else ""


def other_way(s, scratch, paid, over):
    """The price of the same week with ExecuTorch when the settings leave it out, and without it when they ask for it, as one
    line; "" when no list has a row that waits for this setting. paid = {device: its jobs} as the settings have it, over =
    the jobs of it that were not planned for the limit. What the limit takes of the other week and not of this one stands in
    the line, for it makes the other price lower. Whatever this plan says on its way is about a week that nobody asked for,
    so it is not shown."""
    line = "without ExecuTorch" if s["executorch"] else 'with ExecuTorch too ("executorch": true in the settings)'
    plans, silent = {}, Log(s)
    silent.out = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        week = outside_a_run({**s, "executorch": not s["executorch"]}, silent, Folder(scratch), list(paid), "week", True)
        for device in paid:
            context = Context(week, device)
            if settings.waits(context.settings["lists"][device]):
                plans[device] = week.driver(device).plan(context)
    if not plans:
        return ""
    why = [skip["reason"] for planned in plans.values() for skip in planned["skips"]
           if skip["row"].split()[1] == "executorch" and skip["reason"] != cloud.OVER_BEFORE.format(week.cloud.limit)]
    if why:
        return f"{line}: no price, {why[0]}"
    other = {**paid, **{device: planned["parts"] for device, planned in plans.items()}}
    minutes = within_the_limit(week, other)[1]
    out, older = cut_of(week, other)
    out += [cloud.slug(f"{device}-{model}") for device, planned in plans.items() for model in planned["list"].get("over_limit") or []]
    here, here_older = cut_of(week, paid)
    less = [name for name in out if name not in {*here, *over}]
    less += [f"the new version in {name}" for name in older if name not in here_older]
    return (f"{line}: about {minutes:.0f} minutes, {minutes * week.cloud.price:.2f} dollars"
            + (f", without {', '.join(less)} (over the limit)" if less else ""))


def show(s, log, first):
    """The plan of every device with its minutes and dollars, and where the limit cuts it. The tables come after the last plan, for only then it is
    known which jobs the limit leaves out: those have no minutes and dollars in their columns, so the columns add up to the sum below."""
    check_lists({**s, "devices": [first] if first else s["devices"]}, bool(first))
    with tempfile.TemporaryDirectory() as scratch:
        week = outside_a_run(s, log, Folder(scratch), [first] if first else s["devices"], "first" if first else "week", True)
        sys.path.append(os.path.join(settings.ROOT, "scripts", "history_page"))
        page_names = importlib.import_module("names")        # the names of the page
        paid, over, lists, lost, plans = {}, [], {}, [], {}
        for device in week.claim["devices"]:
            try:
                driver = week.driver(device)
            except ImportError:
                continue
            if device == settings.THIS_MAC and mac_look(s, log, week.index, dry_run=True):
                continue
            ctx = Context(week, device)
            planned = plans[device] = driver.plan(ctx)
            lists[ctx.settings["lists"][device]] = settings.kind_of(device)
            lost += planned.get("lost") or []
            if settings.in_cloud(device):
                paid[device] = planned["parts"]
        if week.claim.get("omitted"):
            print(week.claim["omitted"])
        jobs = in_order(paid)
        forms, minutes = within_the_limit(week, paid) if week.cloud else ([], 0)
        form_of = {job["name"]: form for job, form in zip(jobs, forms)}
        for device in week.claim["devices"]:
            if device not in plans:
                if device == settings.THIS_MAC:
                    continue
                print(f"\n{device}: this version has no driver for it")
                continue
            planned, free = plans[device], not settings.in_cloud(device)
            if device == settings.THIS_PHONE:
                week.driver(device).show(planned)
                continue
            print(f"\n{device}  {planned.get('device_name', '')}\n  {'job':<44} {'rows':>4} {'minutes':>8}"
                  + ("" if free else f" {'dollars':>8} {'at most':>8}") + "  runtimes / model")
            for part in planned["parts"]:
                words = part["rows"][0].split()
                model = page_names.model_name("/".join([words[2], *(w[len("file="):] for w in words if w.startswith("file="))]))
                form = part if free else form_of[part["name"]]      # what the limit leaves of the job
                if not form:
                    print(f"  {part['name']:<44} {'-':>4} {'-':>8} {'-':>8} {'-':>8}  {model}, over the limit "
                          f"({part['minutes'] * week.cloud.price:.2f} dollars, {week.cloud.most(part):.2f} at most)")
                    continue
                runtimes = dict.fromkeys(page_names.runtime_of(*row.split()[:2])[0] for row in form["rows"])
                print(f"  {part['name']:<44} {len(form['rows']):>4} {form['minutes']:>8.1f}" + (
                    "" if free else f" {form['minutes'] * week.cloud.price:>8.2f} {week.cloud.most(form):>8.2f}")
                    + f"  {', '.join(runtimes)} / {model}" + ", without the new version" * (form is not part))
                if device == settings.THIS_MAC and part["note"]:
                    print(f"    Not yet: {part['note']}")
            if planned.get("disk"):
                print(f"  {planned['disk']}")
            if planned.get("program"):
                print(f"  {planned['program']}")
            if planned.get("turns"):
                print(f"  {planned['turns']}")
            if planned["list"].get("later"):
                print(f"  not in this week, further down in the list: {', '.join(planned['list']['later'])}")
            if models := planned["list"].get("over_limit"):
                print(f"  not in this week, over the limit by the estimate: {', '.join(models)}")
                own = release.own_builds(row for part in planned["parts"] for row in part["rows"])
                over += [(cloud.slug(f"{device}-{model}"), own) for model in models]
            left = {}
            for skip in planned["skips"]:
                if not models or skip["reason"] != cloud.OVER_BEFORE.format(week.cloud.limit):      # else a row of these models
                    left.setdefault(skip["reason"], []).append(skip["row"].split())
            for why, rows in left.items():
                word = 2 if why == release.AHEAD else 1       # the models, else the runtimes
                what = f"{len(rows)} rows of {', '.join(sorted({words[word] for words in rows}))}" if len(rows) > 1 else " ".join(
                    [*rows[0][1:4], *(w for w in rows[0] if w.startswith(("backend=", "beside=")))])
                print(f"  left out: {what}: {why}")
        if week.cloud:
            limit = week.cloud.limit
            print(f"\nabout {minutes:.0f} minutes, {minutes * week.cloud.price:.2f} dollars at {week.cloud.price:g} a minute, "
                  f"limit {limit:g}; nothing was billed")
            for device, parts in paid.items():
                if wait := sum(form.get("wait_minutes", 0) for form in forms if form and form["name"] in {part["name"] for part in parts}):
                    print(f"{plans[device].get('device_name', device)}: a run on the CPU waits until the phone is back at its usual clock; on cool phones that "
                          f"takes no time, on warm ones up to {wait:.0f} minutes, {wait * week.cloud.price:.2f} dollars more")
            slow = [(job, form, late) for job, form, late in zip(jobs, forms, week.cloud.forms([warm(job) for job in jobs])) if form]
            for what, names in (("without the new version", [job["name"] for job, form, late in slow if form is job and late and "pinned_only" in job and "pinned_only" not in late]),
                                ("not measured", [job["name"] for job, form, late in slow if not late])):
                if names:
                    print(f"if all of them wait that long, over the limit of {limit:g} dollars, {what}: {', '.join(names)}")
            if not first and (line := other_way(s, scratch, paid, [name for name, _ in over])):
                print(line)
            builds = {job["name"]: release.own_builds(job["rows"]) for job in jobs}
            fell = {}
            for job in (job for job, form in zip(jobs, forms) if form and form is not job):
                build = builds[job["name"]]
                fell.setdefault(release.WITHOUT.format(build) if build else job.get("without", "without the new version"), []).append(job["name"])
            for name, build in [*((job["name"], builds[job["name"]]) for job, form in zip(jobs, forms) if not form), *over]:
                fell.setdefault(f"not measured, {release.NEITHER.format(build)}" if build else "not measured", []).append(name)
            for what in filter(fell.get, fell):
                print(f"over the limit, {what}: {', '.join(fell[what])}")
            if forms == jobs and not over:
                print("by the estimate all jobs are within the limit")
        for path, kind in lists.items():
            for n, (why, models) in enumerate(release.not_yet(path).items()):
                print(("" if n else f"\nfollowed, but not in the list for {kind} yet:\n") + f"  {why}: {', '.join(models)}")
        if lost:
            print(f"\ncannot be had now, so this plan ends with exit code 1: {'; '.join(dict.fromkeys(lost))}")
        less = week.without(plans)
        if less:
            print("\nless than was asked" + ", so this plan ends with exit code 1" * any(less.values()) + "".join(f"\n  {words}" for words in less))
        if week.cloud and (words := without_a_job(week.cloud, in_order(paid))):
            print(f"\ncloud-week: nothing was billed: {words}")
            return 2
    return 1 if lost or any(less.values()) else 0


def fetch(s, log, last):
    """--fetch: download by day what the local devices need at night."""
    devices = [d for d in s["devices"] if not settings.in_cloud(d)]
    if not devices:
        return last(2, "--fetch is for this-mac or this-phone, and the settings name neither")
    week = outside_a_run(s, log, Folder(s["results"]), devices)
    look = mac_look(s, log, week.index, fetch=True) if settings.THIS_MAC in devices else None
    if look and devices == [settings.THIS_MAC]:
        return last(*look)
    missing = [line for d in devices if not (look and d == settings.THIS_MAC)
               for line in week.driver(d).fetch_all(Context(week, d))]
    for line in missing:
        log(line)
    summary = f"{len(missing)} things are still missing" if missing else "everything is here"
    if look:
        code, line = look
        return last(max(code, int(bool(missing))), f"this-mac: {line}. this-phone: {summary}")
    return last(int(bool(missing)), summary)


# ---------------------------------------------------------------- the command
def arguments(argv):
    ap = argparse.ArgumentParser(prog="bench cloud-week", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--settings", default=settings.FILE)
    ap.add_argument("--first", action="store_true", help="one phone, one model, LiteRT-LM and llama.cpp in turns")
    ap.add_argument("--device", help="with --first: the phone (default: the first one of the settings)")
    ap.add_argument("--stand-in", action="store_true", help="with --first: see a whole run without an account; made-up numbers")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--release", metavar="RUNTIME=TAG", help="this-mac: start or repeat a look at this release")
    ap.add_argument("--fetch", action="store_true", help="this-mac or this-phone: download by day what its night needs")
    args = ap.parse_args(argv)
    if args.release and (args.stop or args.first):
        ap.error("--release cannot go with --stop or --first")
    if args.device and not args.first:
        ap.error("--device goes with --first; a weekly run takes the devices of the settings")
    if args.stand_in and sorted(argv) != ["--first", "--stand-in"]:
        ap.error("--stand-in goes with --first and nothing else")
    return args


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if schedule and {"--install-schedule", "--remove-schedule", "--schedule-status"} & set(argv):
        return schedule.main(argv)
    args = arguments(argv)
    if args.stand_in:
        import stand_in
        return stand_in.main()
    try:
        s = settings.load(args.settings, args.dry_run, first=args.device)
    except SystemExit as exc:
        print(f"cloud-week: {exc}")
        return 2
    log, state, runs = Log(s), "error", None
    try:
        code, line, state, runs = start(s, args, log)
    finally:
        if s["alive"] and by_schedule() and not (args.dry_run or args.fetch or args.stop or args.release):
            alive(s, log, state, runs)
    if line is not None:
        print(f"cloud-week: {line}", file=log.out, flush=True)
    return code


def start(s, args, log):
    """One start may finish several runs. Only its last answer goes to the schedule."""
    untold, runs = False, {}
    if s["cloud"] and "CI" not in os.environ and sys.stdout.isatty() and not (args.stop or args.fetch or args.release):
        print(settings.who_pays(s, args.settings, args.dry_run), flush=True)
    if not os.path.isfile(args.settings):
        log(f"no {args.settings} here: every setting has its default")

    def last(code, line, state="error", missing=None):
        if untold:
            code, line = code or 1, f"{line}; a text for the setting tell did not go out, the next start sends it again"
        line = log.clean(line)
        if missing and "CI" not in os.environ:
            line = line.replace("<bucket>", missing.bucket)
        return code, line, state, runs
    first = None
    if args.first:
        first = args.device or next((d for d in s["devices"] if os.path.isfile(settings.list_of(s, d, True))), "")
        if not os.path.isfile(settings.list_of(s, first, True)):
            return last(2, "--first needs a cloud phone: name one with --device")
    def nothing(exc, state="error"):
        """Settings or sign-in wrong, or the results folder is away. A start that nobody watches tells it too, once a day."""
        words = f"nothing was billed: {log.clean(str(exc) or type(exc).__name__)}"
        folders = [os.path.join(s["results"], "log"), os.path.expanduser("~/.cache/edge-llm-bench/not-started")]
        if s["tell"] and not (args.dry_run or args.fetch or args.stop or sys.stdout.isatty()):
            for folder in folders[bool(measured_files.missing_volume(s["results"])):]:
                path = os.path.join(folder, f"{time.strftime('%Y-%m-%d')}-nothing")
                try:
                    os.makedirs(folder, exist_ok=True)
                    if not os.path.exists(f"{path}.txt"):
                        with open(f"{path}.txt", "w") as fh:
                            fh.write(f"The weekly run did not start. {words[0].upper()}{words[1:]}\n")
                        if why := call(s, "tell", f"{path}.txt", f"{path}-told.txt"):
                            os.remove(f"{path}.txt")       # not said: the next start that fails says it, today too
                            words += f"; the command of the setting tell failed ({why})"
                    break
                except OSError:     # nothing can be written there: the text goes out from the home folder
                    continue
        return last(2, words, state, exc if isinstance(exc, MissingBucket) else None)

    ends = []

    def cut(*_):
        ends.append(True)
        raise Cut()

    def go_on():
        """Python drops what a handler raises while a finalizer runs, for example one that closes a connection."""
        if ends:
            raise Cut()
    for number in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(number) != signal.SIG_IGN:      # nohup
            signal.signal(number, cut)
    done, seen = None, set()
    while True:
        lease = None
        try:
            if not (seen or args.dry_run or args.stop and s["cloud"]) and (disk := measured_files.missing_volume(s["results"])):
                log(f"not connected: the disk {os.path.basename(disk)}")
                return nothing("the results folder lies on a disk that is not connected", "disk")
            if args.release:
                return last(*mac_look(s, log, release.index_for(s), manual=args.release, dry_run=args.dry_run, fetch=args.fetch))
            if args.dry_run:
                if s["cloud"]:
                    before_paid_job.dry_run()
                code = show(s, log, first)
                if code == 2:       # its last line is the one with which the run itself would end
                    return code, None, "dry", runs
                return last(code, "dry run, nothing was started or billed" +
                            ("; part of the plan cannot be had now, see above" if code else ""))
            if args.fetch:
                return fetch(s, log, last)
            if not seen:
                if s["cloud"]:
                    run_ddp.access_token()
                store = Bucket(s["bucket"], s["name"]) if s["cloud"] else Folder(s["results"], log)
                runs, index = known_runs(store, s), release.index_for(s)
                untold = not (args.stop or tell_again(s, log, store, runs))
            known = set(runs)
            if args.stop:
                running = [r for r, c in runs.items() if not c["end"]]
                if not running:
                    return last(0, "nothing runs")
                write_doc(store, f"state/{running[0]}/stop.json", {"at": round(store.now())})
            run, claim = (running[0], runs[running[0]]) if args.stop else choose(store, s, runs, index, first)
            if run is None:
                remember_week(s, runs)
            if run is None and not first and not seen and (result := mac_look(s, log, index, runs)):
                return last(*result, outcome(result[0]))
            if run is None or run in seen:
                return last(*done) if done else last(0, claim, "busy" if claim.startswith("another start") else "idle")
            lease = cloud.Lease(store, run, uuid.uuid4().hex[:12], go_on)
            if not lease.take():
                if not args.stop:
                    return last(0, f"another start works on run {run}", "busy")
                log(f"run {run} is told to stop: the start that works on it cancels its jobs. If that start is gone, this one "
                    f"does it in at most {cloud.LEASE_S / 60:.0f} minutes")
                while not lease.take():
                    time.sleep(cloud.POLL_S)
                    if read_doc(store, f"state/{run}/end.json"):
                        return last(0, f"run {run}: stopped")
        except (StoreError, SystemExit, OSError, ValueError) as exc:     # ValueError: a row of a list that nobody can read
            return nothing(exc)
        except (Cut, KeyboardInterrupt):
            return last(1, "cut off before anything was handed in; the next call goes on", "cut")
        seen.add(run)
        log(f"run {run}: {', '.join(claim['devices'])}")
        ended, this = False, None
        try:
            if not by_schedule():       # run_line reads it: one start by a person makes the whole run a person's
                store.create(f"state/{run}/by-hand", b"person\n")
            this = Week(s, log, store, run, claim, lease, runs, index)
            code, line = this.go()
            claim["end"] = read_doc(store, f"state/{run}/end.json")
            ended = claim["end"] is not None
            if claim["kind"] == "week":
                remember_week(s, runs)
            state = outcome(code) if ended else "pending"
        except cloud.Lost:
            return last(0, f"another start has taken run {run} over", "busy")
        except (Cut, KeyboardInterrupt):
            state = "cut"
            away = "its jobs in the cloud go on, and " if any(map(settings.in_cloud, claim["devices"])) else ""
            code, line = 1, f"run {run} was cut off here; {away}the next call takes it up"
        except (cloud.NoAnswer, StoreError, OSError, SystemExit) as exc:
            words = str(exc) or type(exc).__name__
            state = "error"
            code, line = 1, f"run {run} stopped: {words}; the next call takes it up"
            with contextlib.suppress(StoreError, OSError, SystemExit):
                if this:
                    this.stuck(words)
        with contextlib.suppress(StoreError, OSError, SystemExit):
            lease.give_back()
        untold = untold or bool(this and this.untold)
        if args.stop and ended:
            return last(0, line)
        if not ended or run not in known:
            return last(code, line, state)
        # this start only ended what an earlier one began: something else may be due today
        done = code, line, state
        log(line)


if __name__ == "__main__":
    sys.exit(main())
