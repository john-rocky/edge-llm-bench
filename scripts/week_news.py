#!/usr/bin/env python3
"""week_news: how the week on rented phones (./bench cloud-week) stands, in at most seven lines, read from its bucket.

  python3 scripts/week_news.py                 # the lines of now, with the key gcloud has on this computer
  python3 scripts/week_news.py --folder DIR    # the same from a copy of the week's folder in the bucket (state/, raw/)
  python3 scripts/week_news.py --fetch DIR     # that copy, the results unpacked: ./bench page --results DIR builds the page from it

Whichever computer ran it, a week leaves its state and its results in the bucket. The numbers stand in no public log, so
the morning check (scripts/night_report.py) shows them on the computer that has the key:

  one line    the week is over, under way, or has not begun, with its hour
  the text    what changed (page/<run>.txt, at most five lines), until a sheet of an earlier day holds it
  one call    for what does not heal by itself: a week that has not begun though a daily start would have begun it, a run
              nobody has gone on with for more than a day or that is not over after two, three tries in a row without a
              number, a list the limit has cut or a part that is missing three weeks in a row, a run without its page or its
              text, a week not read on three mornings in a row

It only reads the bucket; with --lines it adds the lines of the runs to a file of this computer. No key, no network and no folder are one line and at first no call. The morning check starts this program first of
all (ask) and takes its answer when it comes to it: gcloud alone may take five seconds. It waits at most WAIT_S then,
whatever hangs. What did not come in time is said, and asked for again the next morning.
Text: docs/morning-check-v1.md.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
import datetime
import glob
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_PATHS = os.path.join(ROOT, "ops", "local-paths.json")
API = os.environ.get("BENCH_STORAGE_ENDPOINT", "https://storage.googleapis.com")     # as scripts/cloud_week/store.py has it
TIMER = "com.edge-llm-bench.cloud-week"     # the launchd agent, where this computer starts the week
FETCH_S = 1200
ASK_S = 20              # the program asks for so long at most,
WAIT_S, LAST_S = 5, 0.8     # and the sheet, when it wants the answer, waits so long: LAST_S before the end the program says what it has
LINES, TEXT_LINES = 7, 5        # of the sheet at most, the calls among them; and of the text
DAY = 86400
# the rules of scripts/cloud_week/week.py: a week may begin SLACK before its day; one without a number is tried again after
# AGAIN_S, MORE_TRIES times
DAYS, SLACK, AGAIN_S, MORE_TRIES = 7, 12 * 3600, 6 * 3600, 2
LATE_S = 3 * 3600       # a daily start comes this much late at most
CUTS = 3                # so many weeks in a row whose list the limit has cut are a call: the same rows at its end are never measured
MORNINGS = 3            # so many in a row on which the week was not read are a call: one that never begins would go unseen
NOT_READ = "the cloud week: not read, "
RUN = re.compile(r"\d{4}|f[0-9a-f]{6}")
NEWEST = 6              # so many numbered runs are read: the week, the one before it, its tries
MOST_BYTES = 64 << 20   # a results folder larger than this is not fetched for its text
RESULTS = ("cloud:cut", "cloud:part", "cloud:page")       # what the log of a computer that starts the week does not say
COPY = "/tmp/cloud-week"        # where the commands of a call put --fetch's copy
CHILDREN, OVER, LOCK = [], threading.Event(), threading.Lock()      # the gcloud processes, ended with this one: none starts once it is over


class Enough(Exception):
    """The sheet wants its answer now."""


class Unread(Exception):
    """Why nothing could be read, in words for the line."""


# ---------------------------------------------------------------- where the week's files are

class Folder:
    """A copy of the week's folder on this computer."""

    def __init__(self, path):
        self.path = path

    def folders(self, prefix):
        try:
            return sorted(e.name for e in os.scandir(os.path.join(self.path, prefix)) if e.is_dir())
        except OSError:
            return []

    def files(self, prefix):
        """{name: when it was written} of the names that begin so"""
        found = (os.path.relpath(os.path.join(top, f), self.path) for top, _, names in os.walk(os.path.join(self.path, os.path.dirname(prefix))) for f in names)
        return {name: f"{os.path.getmtime(os.path.join(self.path, name)):020.6f}" for name in found if name.startswith(prefix)}

    def read(self, name):
        try:
            with open(os.path.join(self.path, name), "rb") as fh:
                return fh.read(MOST_BYTES)
        except FileNotFoundError:
            return None

    def link(self, name):
        return os.path.join(self.path, name)


class Bucket:
    """gs://<bucket>[/<prefix>]: the names are relative to <prefix>/edge-llm-bench/<name of the week's settings>/."""

    def __init__(self, url, name, token, until):
        self.bucket, _, prefix = url.removeprefix("gs://").strip("/").partition("/")
        self.root, self.token, self.until = "/".join(x for x in (prefix, "edge-llm-bench", name) if x) + "/", token, until

    def get(self, path, what):
        """The body of the answer, None when there is no such thing."""
        ask = urllib.request.Request(f"{API}/storage/v1/b/{self.bucket}/o{path}", headers={"Authorization": f"Bearer {self.token}"})
        try:
            with urllib.request.urlopen(ask, timeout=max(0.1, self.until - time.monotonic())) as answer:
                return answer.read(MOST_BYTES)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise Unread(f"{what} was refused (HTTP {e.code})" + ("; the key of this computer has no right to it" if e.code in (401, 403) else ""))
        except OSError as e:        # urllib's URLError and a timeout are both one
            raise Unread(f"no answer from the bucket ({type(getattr(e, 'reason', e)).__name__})")

    def pages(self, prefix, **more):
        page = ""
        while True:
            body = self.get("?" + urllib.parse.urlencode({"prefix": self.root + prefix, **more, **({"pageToken": page} if page else {})}), "the list of the bucket")
            if body is None:
                raise Unread("there is no such bucket")
            doc = json.loads(body)
            yield doc
            page = doc.get("nextPageToken")
            if not page:
                return

    def folders(self, prefix):
        return sorted(p[len(self.root + prefix):].strip("/") for doc in self.pages(prefix, delimiter="/", fields="prefixes,nextPageToken")
                      for p in doc.get("prefixes", []))

    def files(self, prefix):
        return {item["name"][len(self.root):]: item.get("timeCreated") or "" for doc in self.pages(prefix, fields="items(name,timeCreated),nextPageToken")
                for item in doc.get("items", [])}

    def read(self, name):
        return self.get(f"/{urllib.parse.quote(self.root + name, safe='')}?alt=media", "a file of the bucket")

    def link(self, name):
        return f"https://storage.cloud.google.com/{self.bucket}/{urllib.parse.quote(self.root + name)}"


def gcloud(*words, until):
    """What gcloud printed. It gets a process group of its own: its python child goes with it."""
    with LOCK:
        if OVER.is_set() or time.monotonic() >= until:
            raise Unread("no answer in time")
        try:
            p = subprocess.Popen(["gcloud", *words], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        except OSError:
            raise Unread("this computer has no gcloud")
        CHILDREN.append(p)
    try:
        out, err = p.communicate(timeout=max(0.1, until - time.monotonic()))
    except subprocess.TimeoutExpired:
        end(p)
        raise Unread("gcloud gave no answer in time")
    if p.returncode or not out.strip():
        said = next((ln for ln in err.splitlines() if ln.strip()), f"exit {p.returncode}")
        raise Unread(f"no sign-in on this computer ({short(nameless(said), 160)}); type: gcloud auth login")
    return out.strip()


def end(*children):
    for p in children:
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass


def token(until):
    """The key android/ddp/run_ddp.py takes: gcloud's own sign-in, else its application-default one."""
    try:
        return gcloud("auth", "print-access-token", until=until)
    except Unread as first:
        try:
            return gcloud("auth", "application-default", "print-access-token", until=until)
        except Unread:
            raise first


def bucket(s, until):
    """The bucket of the setting, else the one android/ddp/run_ddp.py takes: <gcloud's project>-devicerun."""
    with ThreadPoolExecutor(2) as pool:
        key = pool.submit(token, until)
        project = None if s.get("bucket") else pool.submit(gcloud, "config", "get-value", "project", until=until)
        key = key.result()      # first: without a sign-in its words say what to type
        return Bucket(s.get("bucket") or f"gs://{project.result()}-devicerun", s.get("name") or "week", key, until)


# ---------------------------------------------------------------- what it holds

def collect(store, now, facts):
    """Fill facts, the most needed first, so that a slow network costs the text and not the state: "weeks" and "news" (the
    newest run with results), then "open" (how far a week is that is not over) or "lacks" (what one has no number of), then "text"."""
    runs = [r for r in store.folders("state/") if RUN.fullmatch(r)]
    runs = [r for r in runs if r.isdigit()][-NEWEST:] + [r for r in runs if not r.isdigit()]
    with ThreadPoolExecutor(12) as pool:
        def docs(names):
            return [None if data is None else json.loads(data) for data in pool.map(store.read, names)]
        claims, ends = docs([f"state/{r}/claim.json" for r in runs]), docs([f"state/{r}/end.json" for r in runs])
        known = sorted(({**c, "run": r, "end": e} for r, c, e in zip(runs, claims, ends) if c and c["epoch"] <= now), key=lambda c: c["epoch"])
        weeks = [c for c in known if c["kind"] == "week"]
        done = [c for c in known if c["kind"] != "first" and c["end"] and c["end"]["numbers"]]
        news = max(done, key=lambda c: c["end"]["ended"], default=None)
        facts.update(weeks=weeks, news=news)
        import other_repository
        route = other_repository.route(ROOT)
        if route:
            runs = [run for run, claim in zip(runs, claims) if claim and claim.get("devices")
                    and not (route.cloud | route.keys) & set(claim["devices"])]
        facts["lines"] = [data.decode("utf-8", "replace").strip() for data in pool.map(store.read, [f"state/{r}/line.tsv" for r in runs]) if data]
        if weeks and not weeks[-1]["end"]:
            run = f"state/{weeks[-1]['run']}/"
            names = sorted(store.files(run))
            lease = [n for n in names if n.startswith(run + "lease/")]
            facts["open"] = {"jobs": jobs([n[len(run + "jobs/"):] for n in names if n.startswith(run + "jobs/")]),
                             "until": docs(lease[-1:])[0]["until"] if lease else weeks[-1]["epoch"]}
        elif weeks and weeks[-1]["end"]["code"] in (1, 4):       # why a phone has no number, or not all of them
            last = weeks[-1]
            answers = docs([f"state/{last['run']}/device-{d}.json" for d in last["devices"]])
            facts["lacks"] = [(d, a["state"], a.get("why") or "; ".join(a.get("lost") or [])) for d, a in zip(last["devices"], answers)
                              if a and a["state"] != "complete"]
        if news:
            facts["text"] = text(store, news, docs)


def jobs(names):
    """(jobs that are over, jobs handed in) from the names <job>.<attempt>.<sent|made|end>.json."""
    last, over = {}, set()
    for n in names:
        job, attempt, what = n.removesuffix(".json").rsplit(".", 2)
        if what == "sent":
            last[job] = max(last.get(job, 0), int(attempt))
        elif what == "end":
            over.add((job, int(attempt)))
    return sum((job, n) in over for job, n in last.items()), len(last)


def text(store, news, docs):
    """The short text of a run, how many numbers changed, what it cost and where its page is."""
    run = news["run"]
    closed, there = store.files(f"state/{run}/device-"), store.files(f"page/{run}.")
    devices = docs(sorted(closed, key=closed.get, reverse=True))
    paid = [float(x) for d in devices for x in re.findall(r" minutes, (\d+\.\d\d) dollars", d.get("line") or "")[:1]]
    out = {"page": store.link(f"page/{run}.html") if f"page/{run}.html" in there else None, "money": [sum(paid) if paid else None, news.get("limit")]}
    for said, changes in texts(store, run, [f for d in devices for f in d["folders"]], there):
        lines = [short(re.sub(rf"\S*page/{run}\.html", "", ln), 900) for ln in said.decode("utf-8", "replace").splitlines()]
        if any(lines):
            return {**out, "lines": list(filter(None, lines))[:TEXT_LINES], "changed": len(changes.get("cells") or []), "open": len(changes.get("open") or [])}
    return out


def texts(store, run, folders, there):
    """(the short text, changes.json) from every place that has them, the best first. page/<run>.txt and .json are small, and
    whole unless a phone was closed by a later start; the packed results folder of each phone has them too, the one closed
    last the most. A week of an older program has only these."""
    small = None
    if f"page/{run}.txt" in there and f"page/{run}.json" in there:
        small = store.read(f"page/{run}.txt"), json.loads(store.read(f"page/{run}.json"))
        if set(folders) <= set(small[1].get("sittings") or []):
            yield small
    for folder in folders:
        data, got = store.read(f"raw/{folder}.tar.gz"), {}
        if data is None:
            continue
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
                for info in tar:
                    if info.isfile() and info.name in (f"{folder}/digest.txt", f"{folder}/changes.json"):
                        got[info.name.rsplit("/", 1)[1]] = tar.extractfile(info).read()
        except (tarfile.TarError, EOFError, OSError, ValueError):
            continue        # cut off or not one: another phone's folder has the same text
        if len(got) == 2:
            yield got["digest.txt"], json.loads(got["changes.json"])
    if small:
        yield small


def fetch(store, folder):
    """Copy the state and the results of every run into the folder -> how many files."""
    def one(name):
        data = store.read(name)
        if data is None or ".." in name.split("/"):
            return
        if name.endswith(".tar.gz"):
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
                tar.extractall(os.path.join(folder, "raw"), filter="data")
            return
        path = os.path.join(folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
    names = [*store.files("state/"), *store.files("raw/")]
    os.makedirs(os.path.join(folder, "raw"), exist_ok=True)     # two threads that unpack at once would both find it missing, and one fail
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, names))
    return len(names)


def keep_lines(path, lines):
    """Add the lines of the runs to the file that goes out after the heartbeat (scripts/heartbeat.py): each day and machine once,
    only lines of the form, and nothing that stands changes."""
    try:
        import run_lines
        there = ""
        with contextlib.suppress(FileNotFoundError), open(path, encoding="utf-8") as fh:
            there = fh.read()
        text, new, _ = run_lines.added(there, "\n".join(sorted(lines)), each_run=True)
        if new:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(f"{path}.part", "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(f"{path}.part", path)
    except (OSError, ValueError):       # the sheet's lines are what this program is for; the next morning brings these again
        pass


# ---------------------------------------------------------------- what is said

def short(words, limit):
    words = " ".join("".join(c if c.isprintable() else " " for c in str(words)).split())
    return words if len(words) <= limit else words[:limit - 3] + "..."


def nameless(words):
    """The words of gcloud or of the platform without the project and the account: a call leaves this computer."""
    return re.sub(r"[^\s\[\]()<>'\"]+@[^\s\[\]()<>'\"]+", "<account>", re.sub(r"projects/[^/\s'\"]+", "projects/<project>", str(words)))


def clock(seconds):
    return f"{datetime.datetime.fromtimestamp(seconds):%m-%d %H:%M}"


def tries(weeks):
    """How many of the last weeks in a row ended without a number (one ended with --stop is none of them)."""
    n = 0
    for c in reversed(weeks):
        if not c["end"] or c["end"]["numbers"] or c["end"].get("stopped"):
            break
        n += 1
    return n


def cuts(weeks, code=3):
    """How many of the last weeks in a row were complete but for what the limit left out (code 1: ended without a part)."""
    return next((n for n, c in enumerate(reversed(weeks)) if not c["end"] or c["end"]["code"] != code or c["end"].get("stopped")), len(weeks))


def next_begin(weeks):
    """(when the next run of the week is due, when the last daily start that could begin it is over). A daily start at another
    hour than the last one's may come up to SLACK after the day; where two weeks in a row began at the same hour it does not."""
    last = weeks[-1]
    # the settings' own number of days, as the newest claim shows it that followed on another week
    days = next((round((c["due"] - before["epoch"]) / DAY) for before, c in reversed(list(zip(weeks, weeks[1:]))) if c.get("due")), DAYS) or DAYS
    if 0 < tries(weeks) <= MORE_TRIES:
        return last["epoch"] + AGAIN_S, last["epoch"] + AGAIN_S + DAY + LATE_S
    due = last["epoch"] + days * DAY
    steady = len(weeks) > 1 and abs(last["epoch"] - weeks[-2]["epoch"] - days * DAY) < LATE_S
    return due, due + LATE_S + (0 if steady else SLACK)


def first_day(s):
    """(from when on the setting "first" expects the first week, until when)"""
    for form, more in (("%Y-%m-%d %H:%M", LATE_S), ("%Y-%m-%d", DAY + LATE_S)):
        try:
            begin = datetime.datetime.strptime(str(s.get("first") or ""), form).timestamp()
            return begin, begin + more
        except ValueError:
            pass
    return None


def start_step(s, timer):
    """(the command that begins the week or goes on with it, what follows). A week is measured and paid once, however often it is started."""
    if s.get("start"):
        return s["start"], ""
    if timer:
        return f"launchctl kickstart gui/$(id -u)/{TIMER}", "the last line of its log says what came of it"
    return (f"cd {shlex.quote(ROOT)} && gh workflow enable weekly-phones.yml && gh workflow run weekly-phones.yml",
            "GitHub switches a schedule off after 60 days without activity in the repository, and then starts nothing by hand either; gh run list --workflow weekly-phones.yml --limit 3   shows there what came of it, and of the daily starts before")


def open_week(last, facts, now):
    """(how a week stands that is not over, the finding's words or "")"""
    if not facts.get("open"):
        return f"run {last['run']}, begun {clock(last['epoch'])}, is not over; how far it is was not read ({facts.get('unread') or 'no answer in time'})", ""
    (over, sent), until = facts["open"]["jobs"], facts["open"]["until"]
    done = f", {over} of {sent} jobs over" if sent else ""
    if until > now:
        return f"run {last['run']} is under way since {clock(last['epoch'])}{done}", ""
    state = f"run {last['run']}, begun {clock(last['epoch'])}, is not finished{done}; nobody works on it since {clock(until)}"
    if now > until + DAY + LATE_S:
        return state, "and no daily start went on with it"
    if now > last["epoch"] + 2 * DAY + LATE_S:      # each of them takes it up and none ends it: it stops at the same place every day
        return state, "though a daily start goes on with it every day"
    return f"{state}, the next daily start goes on with it", ""


def how_ended(last, facts):
    end = last["end"]
    if end.get("stopped"):
        return "stopped with --stop"
    words = {0: "complete", 1: "a part is missing", 3: "the limit cut its list"}.get(end["code"], "without a number")
    lacks = [f"{device} {'has no number' if state == 'failed' else 'is not complete'}" + (f" ({short(nameless(why), 160)})" if why else "")
             for device, state, why in facts.get("lacks") or []]
    return words + (f": {'; '.join(lacks)}" if lacks else "")


def say(facts, now, s=None, timer=False, told=lambda run, since: None, older=None):
    """(lines, findings) for the sheet, at most LINES together; a finding is (id, person, what, step, print, then). `told`: the
    day of an earlier sheet that holds the text of a run, or None. `older`: when the dashboard job's own weekly run on rented
    phones began last, or None."""
    s, weeks, calls = s or {}, facts.get("weeks"), []
    if weeks is None:
        return [NOT_READ + (facts.get("unread") or "no answer in time")], []

    def call(name, what, mark, step, then):
        calls.append((f"cloud:{name}", True, f"the cloud week {what}", step, mark, then))
    last = weeks[-1] if weeks else None
    if not last:
        begin = first_day(s)
        state = ": the bucket holds none yet" + (f", the first one is due {clock(begin[0])}" if begin else "")
        if begin and now > begin[0]:
            state = f" has not begun: the first one was due {clock(begin[0])} and the bucket holds none"
            if now > begin[1]:
                call("begin", state.strip(), "the first", *start_step(s, timer))
    elif not last["end"]:
        state, stands = open_week(last, facts, now)
        if stands:
            state = f"{state}, {stands}"
            call("stands", f"does not get on: {state}", f"run {last['run']}", *start_step(s, timer))
        state = f": {state}"
    else:
        n, (due, latest) = tries(weeks), next_begin(weeks)
        what = "next try" if 0 < n <= MORE_TRIES else "next one"
        if now > due:
            before = f"the last one, run {last['run']}, began {clock(last['epoch'])}"
            state = f" has not begun: the {what} was due {clock(due)}; {before}"
            if now > latest:
                call("begin", f"has not begun: the {what} was due {clock(due)} and no daily start began it; {before}",
                     f"due {datetime.datetime.fromtimestamp(due):%F}", *start_step(s, timer))
            else:
                state += f". A person is called when it has not begun by {clock(latest)}"
        else:
            how = how_ended(last, facts)
            state = f": run {last['run']} is over since {clock(last['end']['ended'])}, {how}"
            if n > MORE_TRIES:
                state += f"; it was the last of {n} tries in a row that gave no number"
                call("none", f"gives no number: {n} tries in a row, the last one run {last['run']} of {clock(last['epoch'])}, {how}", f"run {last['run']}",
                     f"cd {shlex.quote(ROOT)} && python3 scripts/week_news.py --fetch {COPY} && tail -n +1 {COPY}/state/{last['run']}/jobs/*.end.json",
                     f"it prints the platform's whole answers; once the cause is gone, the first daily start after {clock(due)} measures again")
            elif (n := cuts(weeks)) >= CUTS:
                call("cut", f"was cut by its limit {n} weeks in a row, the last one run {last['run']} of {clock(last['epoch'])}: what stands at the end of its list is never measured", "the limit",
                     f"cd {shlex.quote(ROOT)} && ./bench cloud-week --dry-run",
                     "with --settings and the week's own cloud-week.json it names what does not fit and costs nothing; \"dollars_per_week\" there is the limit, \"models\" and \"lists\" are the list")
            elif (n := cuts(weeks, 1)) >= CUTS:
                call("part", f"ended without a part {n} weeks in a row, the last one run {last['run']} of {clock(last['epoch'])}, {how}", "a part",
                     f"cd {shlex.quote(ROOT)} && python3 scripts/week_news.py --fetch {COPY} && tail -n +1 {COPY}/state/{last['run']}/device-*.json",
                     "it prints what each phone answered")
            state += f"; the {what} is due {clock(due)}"
    lines, news, got = [], facts.get("news"), facts.get("text")
    both = []
    if last and older and min(older, last["epoch"]) > now - DAYS * DAY:
        both = [f"two runs a week on rented phones are paid: the dashboard job's own (begun {clock(older)}) and run {last['run']} of the cloud week (begun "
                f"{clock(last['epoch'])}); once a cloud week is complete, \"ddp_weekly\": false in ops/autopilot/switch.local.json ends the older one"]
    if news and got is not None and not (got.get("lines") and got["page"]):
        lacks = " and ".join(what for what, there in (("page", got["page"]), ("text", got.get("lines"))) if not there)
        call("page", f"has results without their {lacks}: run {news['run']} of {clock(news['epoch'])} is over, and what changed in it was told to nobody"
             if "text" in lacks else f"has results without their {lacks}: run {news['run']} of {clock(news['epoch'])}", f"run {news['run']}",
             f"cd {shlex.quote(ROOT)} && python3 scripts/week_news.py --fetch {COPY} && ./bench page --results {COPY} && ./bench digest --results {COPY}",
             "it builds both here or says why not; once the cause is gone, the next run builds them anew from every run's results")
    if news and got is None:
        state += f"; the text of run {news['run']} was not read ({facts.get('unread') or 'no answer in time'}), the next morning asks again"
    elif news and not got.get("lines"):
        state += f"; the results of run {news['run']} hold no text"
    elif news:
        paid, limit = got["money"]
        n, day = got["changed"], told(news["run"], news["end"]["ended"])
        here = news is last and " is over since " in state
        if here or not day:
            state += (f"; {'' if here else 'run ' + news['run'] + ': '}{n or 'no'} number{'' if n == 1 else 's'} changed"
                      + (f", {got['open']} not decided yet" if got["open"] else "")
                      + (f", {paid:.2f} of {limit:g} dollars" if paid is not None and limit else "") + (f"; its text is in the sheet of {day}" if day else ""))
        if not day:
            lines = [f"run {news['run']}: {got['lines'][0]}", *got["lines"][1:]][:LINES - 1 - len(both) - len(calls)]
            lines[-1] += f" Page: {got['page']}" if got["page"] else " Its page is not there."
    return [f"the cloud week{state}", *lines, *both], calls


def earlier(sheets, now):
    """[(day, path)] of the sheets there are of the days before today's, oldest first. Today's is written anew."""
    today = f"{datetime.datetime.fromtimestamp(now):%F}"
    found = sorted(glob.glob(os.path.join(sheets, "????-??-??.md"))) if sheets else []
    return [(os.path.basename(path)[:10], path) for path in found if os.path.basename(path)[:10] < today]


def line_of(path, head):
    """The first line of a sheet that begins so, without its "- ", or ""."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return next((ln[2:].rstrip("\n") for ln in fh if ln.startswith(f"- {head}")), "")
    except OSError:
        return ""


def told_in(sheets, now):
    """told(run, since): the day of an earlier sheet, written after `since`, that holds the text of the run, or None."""
    def told(run, since):
        first = f"{datetime.datetime.fromtimestamp(since):%F}"
        return next((name[5:] for name, path in earlier(sheets, now) if name >= first and line_of(path, f"run {run}: ")), None)
    return told


def cause(line):
    """(why a week was not read, in one word that stays the same from morning to morning; the command to type; what follows), from
    the sheet's line."""
    top, shows = f"cd {shlex.quote(ROOT)} && ", "python3 scripts/week_news.py"
    prints = "it prints the line as it is now, with its reason"
    for words, name, command, then in (
            ("no sign-in", "sign-in", f"gcloud auth login && {shows}", "it signs in, and " + prints[3:]),
            ("no gcloud", "gcloud", shows, f"{prints}; when it reads the week here, gcloud is not on the PATH of the morning check's launchd agent"),
            ("no right to it", "right", f"gcloud auth list && {shows}", "the account with the star has to be one that may read the bucket"),
            ("no such bucket", "bucket", f"gcloud config get-value project && {shows}",
             "the bucket is that project's, <project>-devicerun, or \"bucket\" of \"cloud_week\" in ops/local-paths.json"),
            ("does not know", "content", shows, prints), ("another form", "content", shows, prints)):
        if words in line:
            return name, top + command, then
    return "no answer", top + f"{shows} --seconds 60", prints


def unread(lines, sheets, now):
    """The finding for a week that was not read on MORNINGS mornings in a row, today's among them, or []. Its mark names every cause of
    these mornings, so the same one is told once and a new one again."""
    if not lines or not lines[0].startswith(NOT_READ):
        return []
    row = [lines[0]]
    for _, path in reversed(earlier(sheets, now)):
        line = line_of(path, NOT_READ)
        if not line:
            break
        row.append(line)
    if len(row) < MORNINGS:
        return []
    _, step, then = cause(lines[0])
    return [("cloud:unread", True, f"the cloud week was not read on {len(row)} mornings in a row, and one that never begins would go unseen: {lines[0][len(NOT_READ):]}",
             step, "; ".join(sorted({cause(line)[0] for line in row})), then)]


# ---------------------------------------------------------------- the sheet's question, and the program it starts

OWN_SWITCH = ("ops", "autopilot", "switch.local.json")      # a checkout without a switch file of its own asks nobody (scripts/switches.py)


def ask(now, probes, sheets, older=()):
    """For scripts/night_report.py: start the program and go on -> a function that gives (lines, findings), at most LINES together.
    `older`: when the dashboard job's own runs on rented phones began. Neither raises, and the function takes at most WAIT_S. `probes`: the check's own; a rehearsal names a folder in it, "cloud_bucket", or gets
    nothing; so does a checkout without its own switch file. A check that breaks in between leaves the program to end by itself."""
    def line(words):
        return [NOT_READ + words], []
    given = probes.given
    if given is not None and not given.get("cloud_bucket"):
        return lambda: ([], [])
    if given is None and not os.path.exists(os.path.join(ROOT, *OWN_SWITCH)):
        return lambda: ([], [])
    command = [sys.executable, os.path.abspath(__file__), "--json", "--now", f"{now:%Y-%m-%d %H:%M:%S}", "--sheets", sheets]
    command += (["--folder", given["cloud_bucket"]] if given is not None else
                ["--lines", os.path.join(ROOT, "logs", "dashboard-job", "runs-cloud-week.tsv")])
    command += ["--timer"] if probes.agent(TIMER) else []
    command += ["--older", f"{max(older):%Y-%m-%d %H:%M}"] if older else []
    try:
        p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except OSError as e:
        p, why = None, f"the question could not be asked ({type(e).__name__})"

    def take():
        if p is None:
            return line(why)
        try:
            try:
                said = p.communicate(timeout=WAIT_S - LAST_S)[0]
            except subprocess.TimeoutExpired:
                p.terminate()       # it says what it has
                said = p.communicate(timeout=LAST_S)[0]
            if not said.strip():
                return line("no answer in its time")
            doc = json.loads(said)
            findings = [tuple(f) for f in doc["findings"]][:2]
            return [str(x) for x in doc["lines"]][:LINES - len(findings)], findings
        except subprocess.TimeoutExpired:
            return line("no answer in its time")
        except (ValueError, KeyError, TypeError, OSError) as e:
            return line(f"its answer has another form ({type(e).__name__})")
        finally:
            if p.poll() is None:
                p.kill()

    def answer():
        lines, findings = take()
        return lines, findings or unread(lines, sheets, now.timestamp())
    return answer


def settings():
    """"cloud_week" of ops/local-paths.json, every key of it optional: {"bucket": "gs://...", "name": the name in the week's own settings,
    "first": "YYYY-MM-DD [HH:MM]", "start": the command a person types when no daily start begins the week}."""
    try:
        with open(LOCAL_PATHS, encoding="utf-8") as fh:
            s = json.load(fh).get("cloud_week")
    except (OSError, ValueError, AttributeError):
        return {}
    return {k: v for k, v in s.items() if isinstance(v, str)} if isinstance(s, dict) else {}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--folder", help="a copy of the week's folder in place of the bucket")
    ap.add_argument("--fetch", metavar="DIR", help="copy the state and the results of every run into this folder, and say nothing else")
    ap.add_argument("--now", metavar="'YYYY-MM-DD HH:MM:SS'", help="as of this time")
    ap.add_argument("--sheets", help="the folder of the earlier sheets: a text that one of them holds is not told again")
    ap.add_argument("--lines", metavar="FILE", help="add the line of each run to this file")
    ap.add_argument("--timer", action="store_true", help="this computer's own timer starts the week")
    ap.add_argument("--older", metavar="'YYYY-MM-DD HH:MM'", help="when the dashboard job's own run on rented phones began last")
    ap.add_argument("--seconds", type=float, default=ASK_S, help="ask for so long at most (default: %(default)s)")
    ap.add_argument("--json", action="store_true", help="for scripts/night_report.py")
    args = ap.parse_args(argv)
    until = time.monotonic() + args.seconds
    now = datetime.datetime.strptime(args.now, "%Y-%m-%d %H:%M:%S").timestamp() if args.now else time.time()
    s, facts = settings(), {}
    if args.fetch:
        try:
            print(fetch(Folder(args.folder) if args.folder else bucket(s, time.monotonic() + FETCH_S), args.fetch), f"files of the week are in {args.fetch}")
            return
        except (Unread, OSError, tarfile.TarError) as e:
            sys.exit(f"not fetched: {e}")

    def read():
        try:
            if os.environ.get("CI") and not args.folder:
                raise Unread("this log may be public")
            collect(Folder(args.folder) if args.folder else bucket(s, until), now, facts)
        except Unread as e:
            facts["unread"] = str(e)
        except Exception as e:      # noqa: BLE001 - whatever the bucket holds, the sheet gets its line
            facts["unread"] = f"the bucket holds something this program does not know ({type(e).__name__}: {short(e, 120)})"

    def enough(*_):
        raise Enough
    asking = threading.Thread(target=read, daemon=True)
    try:
        signal.signal(signal.SIGTERM, enough)
        asking.start()
        asking.join(args.seconds)
    except Enough:
        pass
    signal.signal(signal.SIGTERM, signal.SIG_IGN)       # it says what it has already
    known = dict(facts)     # by now: that gcloud is ended here is no news
    with LOCK:
        OVER.set()
        end(*CHILDREN)
    if args.lines and known.get("lines"):
        keep_lines(args.lines, known["lines"])
    older = datetime.datetime.strptime(args.older, "%Y-%m-%d %H:%M").timestamp() if args.older else None
    lines, findings = say(known, now, s, args.timer, told_in(args.sheets, now), older)
    if args.json:
        print(json.dumps({"lines": lines, "findings": findings}))
    else:
        print("\n".join(lines + [f"a person is needed: {what}\n  Type: {step}" + (f"\n  Then: {then}" if then else "")
                                 for _, _, what, step, _, then in findings]))
    sys.stdout.flush()
    os._exit(0)         # a name server that does not answer holds its thread for longer than anybody waits


if __name__ == "__main__":
    main()
