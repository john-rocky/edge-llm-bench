"""Jobs on Device Run that are paid once: the lease of a run, the money, the sessions and the waiting.

One job is one session. Its name is made from the run and the job, and it stands in the store before the session is
created. A start that was cut off finds its jobs again, and two starts at once get one session: the platform answers a
second request for a name with the first session. Once the platform had a session (its "made" note), its name is never
handed in again, whatever a later look answers: only the platform's own report ends such a job. A job of which nobody
says any more what it did is closed without numbers and counts with the most it can have cost (Cloud._silent).
"""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import datetime
import hashlib
import json
import os
import re
import time
import uuid

import settings as _  # noqa: F401  (puts the drivers' folders on the path)
import before_paid_job
import run_ddp
from store import Folder, StoreError, local_doc, read_doc, write_doc

API = os.environ.get("BENCH_DEVICERUN_ENDPOINT", "https://devicerun.googleapis.com/v1alpha")
PROJECTS = os.environ.get("BENCH_PROJECTS_ENDPOINT", "https://cloudresourcemanager.googleapis.com/v1")
RIGHTS = [f"devicerun.sessions.{right}" for right in ("create", "get", "delete")]
AT_ONCE = 8                  # jobs that run side by side
POLL_S = 30
TAKE_S = 45 * 60             # so long the platform may turn a job away while no other job of the run is there
PHONE_WAIT_S = 45 * 60       # so long a job may wait for a phone; after that and its time limit it is cancelled
SILENT_S = 60 * 60           # so long nothing usable may be heard of a job (Cloud._silent)
STOP_SILENT_S = 10 * 60      # the same after --stop: somebody waits for the end
OVERDUE_S = 60 * 60          # a cancelled session that is still not over after this long is given up
MARGIN_MIN = 3               # pushing and pulling files, beside the job's own time limit
TRIES = 2
PHONE_LOG = "system.log"     # what the whole phone wrote during a job: over 100 MB for 20 minutes on an iPhone
LEASE_S, RENEW_S = 15 * 60, 5 * 60
STOPPED, LEFT, OVER = "stopped with --stop", "not measured in time", "over the limit of {:g} dollars"
OVER_BEFORE = f"{OVER} by the estimate"         # a model that is not even planned (release.affordable)


class Lost(Exception):
    """Another start has taken the run over."""


class NoAnswer(Exception):
    """Nobody can say what the jobs do. They keep their money, and the next start asks again."""


class Lease:
    """One start at a time works on a run: numbered objects, the newest counts. go_on() raises when this start has to end."""

    def __init__(self, store, run, holder, go_on=lambda: None):
        self.store, self.folder, self.holder, self.n, self.until = store, f"state/{run}/lease/", holder, 0, 0
        self.go_on = go_on

    def take(self):
        """False while another start holds the run."""
        names = self.store.list(self.folder)
        if isinstance(self.store, Folder) and names:
            return self._take_local(names)
        if names:
            self.n = int(re.search(r"(\d+)\.json$", names[-1][0]).group(1))
            newest = read_doc(self.store, names[-1][0])
            if newest["holder"] != self.holder and newest["until"] > self.store.now():
                return False
        return self._next(LEASE_S)

    def _take_local(self, names):
        numbered = [(int(m[1]), name) for name, _ in names
                    if (m := re.fullmatch(r"(\d+)\.json", name.removeprefix(self.folder)))]
        if not numbered:
            return self._next(LEASE_S)
        self.n, name = max(numbered)
        try:
            newest = local_doc(self.store._file(name))
            if newest is None:
                return False
            if newest["holder"] != self.holder and newest["until"] > self.store.now():
                return False
        except (ValueError, KeyError, TypeError):
            try:
                if self.store.mtime(name) + LEASE_S > self.store.now():
                    return False
            except FileNotFoundError:
                return False
            if self._next(LEASE_S):
                self.store.aside(name, "unreadable lease has expired")
                return True
            return False
        return self._next(LEASE_S)

    def _next(self, seconds):
        self.n += 1
        self.until = int(self.store.now() + seconds)       # never later than now for a lease that is given back
        return write_doc(self.store, f"{self.folder}{self.n:05d}.json", {"holder": self.holder, "until": self.until})

    def keep(self):
        """Called again and again while the run works."""
        self.go_on()
        if self.store.now() > self.until - LEASE_S + RENEW_S and not self._next(LEASE_S):
            raise Lost()

    def give_back(self):
        self._next(0)


class Item:
    """One job on its way: waiting, running, over."""

    def __init__(self, job):
        self.job, self.planned, self.name = job, job, job["name"]
        self.state, self.attempt, self.sent, self.end = "waiting", 0, None, None
        self.cancelled, self.cancelled_at = "", 0
        self.made, self.missing, self.silent = 0, 0, 0      # since when the platform has it, has it not, says nothing usable
        self.words = ""                                     # its last answer that was of no use

    def went(self, sent):
        """The note of a job that was sent says in which form."""
        self.sent, self.job = sent, self.planned["pinned_only"] if sent.get("pinned_only") else self.planned


def slug(text, length=40):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:length].strip("-")


def plain(row):
    """A row without the number of its starts, which is another one when a new version stands beside it."""
    return " ".join(word for word in row.split() if not word.startswith("runs="))


def job_names(device, jobs):
    """The names of a phone's jobs, from (label of turns= or None, words, first row) of each. Results and money hang on a name, so no two
    are the same: a job without a label, and one whose label is cut or stands for two, ends in six digits of the hash of its row or label."""
    whole = [slug(f"{device}-{label or words}", 200) for label, words, _ in jobs]
    return [name if label and len(name) <= 40 and whole.count(name) == 1 else
            f"{slug(name, 33)}-{hashlib.sha256((label or row).encode()).hexdigest()[:6]}" for name, (label, _, row) in zip(whole, jobs)]


def seconds(duration):
    return float(str(duration or "0").rstrip("s") or 0)


def billed_minutes(report):
    """The platform's own count of phone time. A session that ran and has none is counted from its start to its end."""
    billing = report.get("billingReport")
    if billing is None:
        parts = [j["billingReport"] for j in report.get("jobReports", []) if j.get("billingReport")]
        billing = {"physicalDeviceDuration": sum(seconds(p.get("physicalDeviceDuration")) for p in parts)} if parts else None
    if billing is not None:
        return round(seconds(billing.get("physicalDeviceDuration")) / 60, 2)
    runs = [e for j in report.get("jobReports", []) for e in j.get("executionReports", [])
            if e.get("startTime") and e.get("endTime")]
    return round(sum(when(e["endTime"]) - when(e["startTime"]) for e in runs) / 60, 2)


def when(text):
    return datetime.datetime.fromisoformat(re.sub(r"\.\d+", "", text).replace("Z", "+00:00")).timestamp()


def kind(report, field):
    """statusType or resultType of a session, job or execution report."""
    return ((report or {}).get(field) or {}).get(f"{field}Type") or ""


def cause(report):
    """The platform's words for a session that did not pass."""
    jobs = report.get("jobReports", [])
    for part in [*(e for j in jobs for e in j.get("executionReports", [])), *jobs, report]:
        summary = (((part.get("result") or {}).get("cause") or {}).get("summary")) or {}
        if summary.get("message") or summary.get("reason"):
            return (summary.get("message") or summary["reason"])[:200]
    return f"the platform says {kind(report, 'result') or 'nothing'}"


def may_start(project):
    """Asked before a new run is written down and gigabytes go up: SystemExit when Google says that the service is off, or
    that this account lacks a right in the project. Any other answer, or none, decides nothing here."""
    def ask(method, url, body=None):
        try:
            status, doc = run_ddp.rest(method, url, body, again=False)
        except OSError:
            return 0, {}
        return status, doc if isinstance(doc, dict) else {}
    status, doc = ask("GET", f"{API}/projects/{project}/locations/global/sessions/no-such-session")
    if status == 403 and "SERVICE_DISABLED" in json.dumps(doc):
        raise SystemExit("Device Run is off in this project. Turn it on: gcloud services enable devicerun.googleapis.com --project=<Cloud project>")
    known, answer = ask("POST", f"{PROJECTS}/projects/{project}:testIamPermissions", {"permissions": RIGHTS})
    lacks = [right for right in RIGHTS if right not in answer.get("permissions", [])] if known == 200 else []
    if lacks:
        raise SystemExit(f"this account lacks {', '.join(lacks)} in this project. The role Device Run Admin holds what the run needs")
    if status == 403:
        raise SystemExit(f"Device Run turns this account away: {str((doc.get('error') or {}).get('message'))[:200]}")


def pull_outputs(store, folder, session, job, phone_log=None, limits=None, left_out=None):
    """The week and the import of an older week read the same files of a session. left_out = a pattern of names that stay in the bucket."""
    prefix = f"/automation/sessions/{session}/"
    top = os.path.join(folder, session)
    files = []
    for name, size in store.list(prefix):
        if name.endswith("/") or name.endswith("/" + PHONE_LOG) != bool(phone_log):
            continue
        rel = name[len(prefix):]
        if not name.startswith(prefix) or "\\" in rel or any(part in ("", ".", "..") for part in rel.split("/")):
            raise StoreError(f"{job}: an output file outside its folder")
        if left_out and left_out.search(rel):
            continue
        if limits:
            limits.add(size)
        files.append((name, size, os.path.join(top, rel)))

    def fetch(entry):
        name, size, path = entry
        if not os.path.isfile(path) or os.path.getsize(path) != size:
            data = store.read(name)
            if data is None or len(data) != size:
                raise StoreError(f"{job}: a session output is missing or incomplete")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".part", "wb") as fh:
                fh.write(data)
            os.replace(path + ".part", path)
    if phone_log and files:
        mb = sum(size for _, size, _ in files) / 1e6
        phone_log(f"{job}: an app ended without a word, the phone's log is fetched, {mb:.0f} MB")
    with ThreadPoolExecutor(AT_ONCE) as pool:
        list(pool.map(fetch, files))


class Cloud:
    """The jobs of one run. others = the other runs of the same week: their money counts too."""

    def __init__(self, settings, store, run, claim, lease, others, log, sleep=time.sleep):
        self.settings, self.store, self.run, self.lease, self.log, self.sleep = settings, store, run, lease, log, sleep
        self.nonce = claim["nonce"]
        self.price, self.limit = settings["dollars_per_minute"], settings["dollars_per_week"]
        self.sessions = f"{API}/projects/{settings['project']}/locations/global/sessions"
        self.paid, self.open = 0.0, {}      # dollars of the jobs that are over; the most each other one can cost
        self.minutes = 0.0                  # this run's own billed minutes
        self.items = {}                     # the jobs of this run that are over, by name
        self.shut = ""                      # why no new job is handed in
        self.heard = 0                      # when the platform last showed a job of this run
        self.over = ""                      # a session of this run that is over: the platform can still show it
        for one in [*others, run]:
            self._read_jobs(one)

    # ------------------------------------------------------------ the money
    def _read_jobs(self, run):
        names = [name for name, _ in self.store.list(f"state/{run}/jobs/")]
        for name in (n for n in names if n.endswith(".sent.json")):
            sent, end = read_doc(self.store, name), name.replace(".sent.json", ".end.json")
            if end not in names and run != self.run:
                # a run that was never finished: the platform knows what its job cost
                status, doc = run_ddp.rest("GET", f"{self.sessions}/{sent['session']}")
                if status == 200 and kind(doc.get("sessionReport"), "status") == "DONE":
                    write_doc(self.store, end, self._summary(sent, doc, ""))
                    names.append(end)
            if end in names:
                self._pay(read_doc(self.store, end), run)
            else:
                self.open[sent["session"]] = sent["most_dollars"]

    def _pay(self, end, run):
        self.open.pop(end["session"], None)
        self.paid += end["dollars"]
        if run == self.run:
            self.minutes += end["minutes_billed"]

    def spent(self):
        """What is gone from the limit: a job that the platform never ended counts with the most it can cost."""
        return round(self.paid + sum(self.open.values()), 4)

    def most(self, job):
        """The most a job can cost: its time limit, not its estimate."""
        return round((job["most_minutes"] + MARGIN_MIN) * self.price, 4)

    def fits(self, job):
        return self.paid + sum(self.open.values()) + self.most(job) <= self.limit + 1e-9

    def forms(self, jobs, spent=0.0):
        """What the limit lets through when each job takes its estimated time -> for each job itself, or its pinned_only form,
        or None. The second jobs of models fall first, each without its new versions and then whole; then new versions, from the
        last job up; then jobs, from the last one up."""
        forms = list(jobs)
        while True:
            dollars = spent
            for n, job in enumerate(forms):
                if job and dollars + self.most(job) > self.limit + 1e-9:
                    break
                dollars += job["minutes"] * self.price if job else 0
            else:
                return forms
            fall = [m for what in ("second", "pinned_only") for m, job in reversed(list(enumerate(forms))) if job and what in job]
            if not fall:
                return forms[:n] + [None] * (len(forms) - n)
            forms[fall[0]] = forms[fall[0]].get("pinned_only")

    # ------------------------------------------------------------ the jobs
    def run_all(self, jobs):
        """Run each job once, in this order, at most AT_ONCE side by side. A job: name (unique in the run), rows, minutes,
        most_minutes (its time limit), request (the session's body); and, if it has rows beside the pinned ones, pinned_only:
        the same job without them, and without: what that is, in words, where it is no new version; and second, if it is a model's second job."""
        items = [Item(job) for job in jobs]
        sent = {name for name, _ in self.store.list(f"state/{self.run}/jobs/")}
        for item in items:
            for n in range(1, TRIES + 1):
                if self._doc(item.name, n, "sent") in sent:
                    item.attempt, item.state = n, "running"
                    item.went(read_doc(self.store, self._doc(item.name, n, "sent")))
                    if self._doc(item.name, n, "made") in sent:
                        item.made = read_doc(self.store, self._doc(item.name, n, "made"))["at"]
                    if self._doc(item.name, n, "end") in sent:
                        item.end = read_doc(self.store, self._doc(item.name, n, "end"))
                        self.over = item.end["session"] if item.end["document"] else self.over
                        item.state = "waiting" if item.end["again"] and n < TRIES else "over"
        while True:
            self.lease.keep()
            if self.store.size(f"state/{self.run}/stop.json") is not None:
                self.shut = STOPPED
            self._send(items)
            for item in [i for i in items if i.state == "running"]:
                self.lease.keep()
                self._look(item)
            if any(i.state == "running" for i in items):
                self.sleep(POLL_S)
            elif not any(i.state == "waiting" for i in items):
                self.items.update({i.name: i for i in items})
                return

    def run_jobs(self, jobs, folder, on_done):
        """What a device driver calls -> one result per job. The week has run the jobs of all phones by then; a job it
        does not know runs now. The output of a finished job comes to <folder>/<session>/, then on_done(job, session
        document) is called. A later start of the same run calls it again, so it has to give the same result twice."""
        new = [job for job in jobs if job["name"] not in self.items]
        if new:
            self.run_all(new)
        for item in (self.items[job["name"]] for job in jobs):
            if item.end and item.end["document"] and (item.end["minutes_billed"] or item.end["result"] == "PASSED"):
                self._pull(item, folder)
                # a results folder may be published: the account's names stay out of it
                on_done(item.job, json.loads(self.log.clean(json.dumps(item.end["document"]))))
        return [self._result(self.items[job["name"]]) for job in jobs]

    def ran(self, job):
        """The form in which a job of the plan went out."""
        return self.items[job["name"]].job

    def _doc(self, name, attempt, what):
        return f"state/{self.run}/jobs/{name}.{attempt}.{what}.json"

    def _send(self, items):
        """Hand in what the limit and the number of jobs side by side allow. The list is cut from its end: when a job does
        not fit any more, none after it is sent. Before that, jobs go out without their new versions, so that the money lasts
        for the pinned ones of the jobs after them."""
        for n, item in enumerate(items):
            if item.state != "waiting":
                continue
            running = [i for i in items if i.state == "running"]
            spent = self.paid + sum(self.open.values()) - sum(i.sent["most_dollars"] - i.job["minutes"] * self.price for i in running)
            job = self.forms([i.planned for i in items[n:] if i.state == "waiting"], spent)[0]
            fits = bool(job) and self.fits(job)
            if self.shut or not (fits or running):
                for left in (i for i in items[n:] if i.state == "waiting"):
                    left.state, left.cancelled = "over", self.shut or OVER.format(self.limit)
                return
            if len(running) >= AT_ONCE or not fits:
                return      # one of the running jobs may end below its time limit
            item.attempt += 1
            session = "-".join(["elb", self.run, slug(item.name), str(item.attempt),
                                uuid.uuid5(uuid.NAMESPACE_URL, f"{self.nonce}/{item.name}").hex[:8]])
            doc = {"session": session, "request_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{self.nonce}/{session}")),
                   "sent": round(self.store.now()), "most_dollars": self.most(job), "pinned_only": job is not item.planned}
            name = self._doc(item.name, item.attempt, "sent")
            item.went(doc if write_doc(self.store, name, doc) else read_doc(self.store, name))
            item.state, item.end, item.cancelled, item.made, item.missing, item.silent = "running", None, "", 0, 0, 0
            self.open[session] = item.sent["most_dollars"]
            action = "reserved" if before_paid_job.command() else "sent"
            self.log(f"{item.name}: {action}{' ' + item.planned.get('without', 'without its new versions') if item.sent.get('pinned_only') else ''}, about "
                     f"{item.job['minutes']:.0f} minutes, at most {self.most(item.job):.2f} dollars")

    def _ask(self, method, path, body=None):
        """(HTTP status, document, words for a status that is no use); 0 when no answer came."""
        try:
            status, doc = run_ddp.rest(method, self.sessions + path, body, again=True)
        except OSError as exc:
            return 0, {}, f"no answer, {type(exc).__name__}"
        doc = doc if isinstance(doc, dict) else {}
        return status, doc, f"HTTP {status} {(doc.get('error') or {}).get('message') or ''}".strip()[:200]

    def _look(self, item):
        """Read the session, create it when it was never there, cancel it when its time is over."""
        now = self.store.now()
        status, doc, words = self._ask("GET", f"/{item.sent['session']}")
        if status == 404 and not item.made:
            self._create(item)
            return
        if status != 200 or not doc:
            # also a refusal: it says nothing about what the job does and costs
            item.silent = item.silent or now
            if words != item.words:
                self.log(f"{item.name}: {words}; asked again later")
            item.words = words
            self._silent(item, now, 400 <= status < 500 and status not in (408, 429))
            return
        item.silent, item.words, self.heard = 0, "", now
        if not item.made:
            self._note_made(item)
        report = doc.get("sessionReport") or {}
        if kind(report, "status") == "DONE":
            self._finish(item, doc, item.cancelled)
            return
        # The platform says RUNNING from the start, also while the job waits for a phone, and shows the phone's times only
        # at the end. So one line covers both: the wait and the whole time limit are over. Waiting is not billed.
        longest = PHONE_WAIT_S + 60 * (item.job["most_minutes"] + MARGIN_MIN)
        why = STOPPED if self.shut == STOPPED else f"not over after {longest / 60:.0f} minutes" if now - item.made > longest else ""
        if why and not item.cancelled:
            item.cancelled, item.cancelled_at = why, now
            self.log(f"{item.name}: {why}, cancelled")
        if item.cancelled:          # said again at every look until the session is over
            self._ask("POST", f"/{item.sent['session']}:cancel", {})
        if item.cancelled and now > item.cancelled_at + OVERDUE_S:
            item.state = "over"     # its money stays reserved: nobody said what it cost
            self.log(f"{item.name}: the platform does not end session {item.sent['session']}, look at it in the console")

    def _silent(self, item, now, refused):
        """Nothing usable is heard of a job that the platform has. This start ends after a while, and the next one asks
        again. Two kinds of job are closed instead, so that they do not hold back the numbers of the others and the next
        week: one the platform refuses to show while it shows others of this run, running or over (somebody deleted it),
        and every one of a run that is over, by --stop or by its age."""
        if self.shut == STOPPED:
            self._ask("POST", f"/{item.sent['session']}:cancel", {})
        if now - item.silent <= (STOP_SILENT_S if self.shut == STOPPED else SILENT_S):
            return
        deleted = refused and (self.heard >= item.silent or (self.over and self._ask("GET", f"/{self.over}")[0] == 200))
        if self.shut in (STOPPED, LEFT) or deleted:
            self._finish(item, {}, f"nobody says what it did and cost ({item.words})", unknown=True)
        else:
            raise NoAnswer(f"the platform says nothing usable about {item.name} ({item.words})")

    def _create(self, item):
        """Hand a job in that the platform does not have. The same name and request id give the same session, so an answer
        that gets lost costs nothing."""
        now = self.store.now()
        item.missing = item.missing or now
        if self.shut:
            self._finish(item, {}, self.shut)
            return
        if now - max(item.missing, self.heard) > TAKE_S:
            self.shut = f"the platform took no job for {TAKE_S / 60:.0f} minutes ({item.words})"
            self._finish(item, {}, self.shut)
            return
        why = before_paid_job.ask(item.name, item.job.get("limit", item.job["most_minutes"]), self.price)
        if why:
            self._finish(item, {}, why)
            return
        status, _, words = self._ask("POST", f"?sessionId={item.sent['session']}&requestId={item.sent['request_id']}",
                                     item.job["request"])
        if status == 409 or 200 <= status < 300:
            self._note_made(item)
        elif status in (0, 408, 429) or status >= 500:
            if words != item.words:
                self.log(f"{item.name}: not taken yet ({words}), handed in again later")
            item.words = words
        else:
            self._finish(item, {}, f"the platform refused the job: {words}")

    def _note_made(self, item):
        item.made = round(self.store.now())
        write_doc(self.store, self._doc(item.name, item.attempt, "made"), {"session": item.sent["session"], "at": item.made})

    def _summary(self, sent, doc, why, unknown=False):
        report = doc.get("sessionReport") or {}
        minutes, result = billed_minutes(report), kind(report, "result") or "NO SESSION"
        dollars = round(minutes * self.price, 4)
        if unknown:
            minutes, dollars, result = round(sent["most_dollars"] / self.price, 2), sent["most_dollars"], "UNKNOWN"
        if why.startswith("not over") and not minutes:
            why = "no phone came: " + why
        return {"session": sent["session"], "result": result, "minutes_billed": minutes,
                "dollars": dollars, "reason": "" if result == "PASSED" else why or cause(report),
                # what cost nothing is tried once more; what ran and failed is not paid twice
                "again": bool(report) and not minutes and result != "PASSED" and why != STOPPED,
                "ended": round(self.store.now()), "document": doc}

    def _finish(self, item, doc, why, unknown=False):
        end = self._summary(item.sent, doc, why, unknown)
        name = self._doc(item.name, item.attempt, "end")
        item.end = end if write_doc(self.store, name, end) else read_doc(self.store, name)
        self._pay(item.end, self.run)
        self.over = item.end["session"] if item.end["document"] else self.over
        again = item.end["again"] and item.attempt < TRIES
        item.state = "waiting" if again else "over"
        self.log(f"{item.name}: {item.end['reason'] or 'done'}, {'counted as ' if unknown else ''}{item.end['minutes_billed']:.1f} "
                 f"minutes, {item.end['dollars']:.2f} dollars" + (", tried once more" if again else ""))

    def phone_log(self, job, folder):
        """The phone's own log of a job, for a driver that has to know why an app ended without a word."""
        self._pull(self.items[job["name"]], folder, log=True)

    def _pull(self, item, folder, log=False):
        """The job's output, scrubbed later by the driver. A file that is here with its full size is not fetched again. The
        phone's own log stays in the bucket until it is asked for."""
        self.lease.keep()
        pull_outputs(self.store, folder, item.sent["session"], item.name, self.log if log else None)

    def _result(self, item):
        end = item.end or {}
        fell = [row for row in item.planned["rows"] if plain(row) not in map(plain, item.job["rows"])]
        return {"name": item.name, "rows": item.job["rows"], **({"over_limit": fell} if fell else {}),
                "state": "complete" if end.get("result") == "PASSED" else "failed",
                "reason": self.log.clean(end.get("reason") or item.cancelled), "session": (item.sent or {}).get("session"),
                "sent": (item.sent or {}).get("sent"), "minutes_estimated": round(item.job["minutes"], 1), "minutes_billed": end.get("minutes_billed", 0),
                "dollars": end.get("dollars", 0)}
