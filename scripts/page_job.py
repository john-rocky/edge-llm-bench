#!/usr/bin/env python3
"""page_job — the dashboard page's own job: build it on the page host for the newest bench commit, commit, push, publish.

  python3 scripts/page_job.py [--switch SWITCH] [--again]

Design: docs/dashboard-autopilot-v1.md, "The page job". A LaunchAgent starts it every ten minutes
(ops/dashboard-v1/com.edge-llm-bench.page-job.plist.template); one runs at a time, a second start ends at once. With the
page host's keys in ops/local-paths.json (dashboard_post.page_host) no post builds a page: this job does, outside every
sitting. Without them it does nothing.

  look     fetch the bench's and the page repo's origin/main. Something to do: a path the page reads (READS) changed since
           the bench commit the published page names, the page repo changed outside dist/ since the published build, or
           the committed files in page_records changed. One build covers every sitting since the last one. When the published
           page names a bench commit that is not on the bench's origin/main, the newest one there is built, and the message
           says so. Between two builds lie at least page_host_min_gap_minutes (170 without the key, so no day has more than 8);
           only the first one after a build that failed does not wait for that
  build    the page repo's commit and any records go to the host as separate git archives; tools/host_build.sh builds the page
           and runs every check, the regression comparison and every unit test there
  compare  the build comes back with its sha256 list, and every file must be as listed
  last look  when page_last_look names a program here, it reads checks/new_words.txt and must exit 0 within 600 seconds
  commit   the listed files over the page repo's commit, on its origin/main. The files are read back out of the new commit and
           compared with the list again
  push     when the switch push_page is on (this checkout's own switch.local.json, scripts/switches.py), as a fast-forward only
  publish  when the switch publish is on, from the files read back out of the commit, compared once more right before, and only
           while this commit is still the newest page on the page repo's origin/main

Each step on this machine begins only while no timing run uses it (the key mac_timing_lock; without the key it does not wait).

Its clone of the page repo (the key page_clone; made on the first run) has no working tree and no branch of its own, so a run
that was killed leaves nothing to clean up: the next run starts from origin/main. What it remembers is in
logs/dashboard-job/page-job.json: the last good build, the last held one, a commit that is not published yet, the builds of the
last 24 hours, the step under way; for a watcher "at", when it was last written, and "trouble", what holds the page and since when
(null when nothing does). What holds the page is said in the ledger (logs/dashboard-job/autopilot-ledger.tsv) once, and again when
it changes. A hold at the last look, commit or push reuses the compared build on matching inputs. Otherwise a failed build
waits for a new commit or an hour. When no build came about (the host away, busy, kept quiet), the next start tries again.

Exit codes: 0 the page is up to date, went out as far as the switches say, or waits for its time; 1 held (the ledger says why); 2 usage.
"""
import argparse
import concurrent.futures
import fcntl
import getpass
import hashlib
import json
import math
import os
import re
import selectors
import signal
import stat
import shutil
import subprocess
import sys
import tarfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import adb_throttle  # noqa: E402
import dashboard_post as dp  # noqa: E402
import switches  # noqa: E402
from session_check import short  # noqa: E402

STATE_NAME = "page-job.json"
ROW_NAME = "page job"           # the ledger's dirs column
# what the page's build and checks read of the bench; the records and the summary are under results/. Of scripts/ everything counts but
# the tests: the page imports about twenty of its modules, those import a hundred more, and a list of names is behind with the next one
READS = ("results", "models", "matrices", "prompts", "devices", "methodology", "ops", "docs/ortgenai-arm-v1.md", "environment.lock.json",
         "android/engine-pins.json", "windows/engine-pins.json", "scripts", "android/bench")
NOT_READ = tuple(f":(exclude,glob){top}/**/{name}" for top in ("scripts", "android/bench") for name in ("test_*", "*selftest*", "testdata/**"))
# the subject of a commit of a built page, by this job, a post or a person
NAMES_BENCH = re.compile(r"^dist: .*?\bfrom the bench at ([0-9a-f]{7,40})\b")
BENCH_REF, PAGE_REF = "refs/page-job/main", "refs/remotes/origin/main"      # the job's own ref in the bench checkout
RETRY_S = 3600                  # after a build that failed
DAY_S = 86400
POLL_S = 1.0                    # between two looks at the timing run's file
HOST_SCRIPT = "tools/host_build.sh"
HOST_WAITS_S = 6300             # beside the build itself: an hour in line there, half an hour of waits for the load, and some more
COPY_LIMIT_S = 120              # for one copy to or from the host; one that is sent has more by its size (copy_limit):
SLOW_LINE = 30_000              # the time it takes at so many bytes a second. The phones' records go out over the same line
BACK_LIMIT_S = 900              # for the built page on its way back over one connection, each time it is fetched. A dead line ends by itself in two minutes
BACK_TRIES, BACK_WAIT_S = 3, 20  # it lies there whole: fetching it again costs minutes, building it again two hours
COPY_LINES = 8                  # it goes in so many pieces at once: over a long way one connection stays slow, however free the line is
RECORD_PATHS = ("--", ".", ":(top,exclude)README.md", ":(top,exclude)FOLDERS.txt")
SSH = ("ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30",
       "-o", "ServerAliveCountMax=4", "-o", "ControlPath=none")
END = re.compile(r"host-build end (\S+) rc=(\d+) page=([0-9a-f]{40}) bench=([0-9a-f]{40}) list=([0-9a-f]{64})")
STEP = re.compile(r"rc (\S+) (\d+) ([0-9.]+)(?: (.+))?")
CUTOFF_NOTICE = re.compile(rb"This page holds the measurements that were in the benchmark by "
                           rb"[A-Za-z]+ [0-9]{1,2}, [0-9]{4}, [0-9]{2}:[0-9]{2} UTC\.")
HOST_EXIT = {124: "the build ran out of time there", 137: "the build was killed there",
             255: "ssh to the page host failed or was cut"}
LOOK_LIMIT_S = 600
LOOK_OUTPUT_LIMIT = 1024 * 1024
HOST_BUSY = (73, 74, 75)        # nothing was built: too little disk, not free after its waits, another build there


class Committing(Exception):
    """The next start will look again."""


def copy_limit(path):
    """The seconds that this file has to reach the host."""
    return COPY_LIMIT_S + os.path.getsize(path) // SLOW_LINE


class Held(Exception):
    """What holds the page."""


def timing_run(path):
    """Whether a timing run uses this computer, as the evening sends see it: a run that only checks answers is none."""
    return bool(path) and adb_throttle.TimingRun(path).on()


def sums(folder, *, regular=False):
    """{path below the folder: sha256} of its files."""
    out = {}
    for d, dirs, names in os.walk(folder):
        if regular and any(os.path.islink(os.path.join(d, n)) for n in dirs):
            raise OSError("link in kept build")
        for n in names:
            if regular and not stat.S_ISREG(os.lstat(os.path.join(d, n)).st_mode):
                raise OSError("non-regular file in kept build")
            with open(os.path.join(d, n), "rb") as fh:
                out[os.path.relpath(os.path.join(d, n), folder)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def differ(folder, listed):
    """The files of the list that are not in the folder with the listed bytes."""
    have = sums(folder)
    return sorted(n for n in listed if have.get(n) != listed[n])


def path_id(path):
    return hashlib.sha256(os.fsencode(path)).hexdigest()


class Job:
    def __init__(self, top, host, sw):
        self.top, self.host, self.sw = top, host, sw
        self.other = None
        self.clone = host["clone"] if host else ""
        self.work = self.clone + ".work"            # emptied before a fresh build
        self.began, self.waited, self.away, self.queued = time.monotonic(), 0.0, 0.0, 0
        self.failed_run = None
        self.row, self.built, self.whole = {"started": dp.now_text()}, False, None
        try:
            with open(os.path.join(top, dp.LOG_REL, STATE_NAME), encoding="utf-8") as fh:
                self.state = json.load(fh)
        except (OSError, ValueError):
            self.state = {}

    # ------------------------------------------------------------ what is kept

    def clean(self, text):
        """Keep names out of diagnostics, without changing the files or the host's protocol."""
        path = self.host and self.host["records"]
        if path:
            text = text.replace(path, "the other records")
            home = os.path.expanduser("~/")
            if path.startswith(home):
                text = text.replace("~/" + path[len(home):], "the other records")
        if self.other:
            text = self.other.sub(lambda m: m[1] or "a folder of the other records", text)
        return text

    def sensitive(self):
        return bool(self.host and (self.host["records"] or self.host.get("last_look"))) or any(
            (self.state.get(k) or {}).get("records") for k in ("good", "local", "pushing", "held")
        )

    def diagnostic(self, text):
        """Raw tool output can contain record values and the words awaiting review."""
        return "" if self.sensitive() else self.clean(text)

    def details(self, text, limit):
        text = short(self.diagnostic(text), limit)
        return f" ({text})" if text else ""

    def save(self, **changes):
        self.state.update(changes, at=int(time.time()))
        path = os.path.join(self.top, dp.LOG_REL, STATE_NAME)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w") as fh:
            json.dump(self.state, fh, indent=1)
        os.replace(path + ".tmp", path)

    def step(self, name):
        """Before each step on this machine: wait until no timing run uses it, and write down what is under way."""
        t0 = time.monotonic()
        while timing_run(self.host["timing"]):
            if self.state.get("step") != f"{name} (waiting)":
                dp.log(f"{name}: waiting, a timing run uses this computer")
                self.save(step=f"{name} (waiting)")
            time.sleep(POLL_S)
        self.waited += time.monotonic() - t0
        self.save(step=name)

    def say(self, why):
        """A ledger line for what holds the page, unless the last one said the same (numbers aside) and no page went out."""
        why = self.clean(why)
        old = self.state.get("trouble") or {"why": "", "since": int(time.time())}

        def reason(w):
            if w.startswith("the last look stopped"):
                return w
            # A fresh commit on each attempt changes the object name in Git's rejection.
            return re.sub(r"\b[0-9a-f]{40}\b|\d+(?:\.\d+)?", "#", w)

        if reason(old["why"]) != reason(why) or self.row.get("push_page", "").startswith("pushed"):
            self.ledger(note=f"page held: {why}")
        self.save(trouble={"why": why, "since": old["since"]})

    def ledger(self, **cols):
        row = {**self.row, **cols}
        dp.write_ledger(self.top, {"ended": dp.now_text(), "dirs": ROW_NAME, **{k: self.clean(v) for k, v in row.items()}})

    def git(self, repo, *args, what, **kw):
        rc, out = dp.git(repo, *args, **kw)
        if rc != 0:
            raise Held(what + self.details(out, 160))
        return out.strip()

    def is_in(self, repo, old, new):
        return bool(old) and bool(new) and dp.git(repo, "merge-base", "--is-ancestor", old, new)[0] == 0

    # ------------------------------------------------------------ look

    def fetch(self):
        """The two newest commits -> (bench, page). The page's first: the bench commit it names was pushed before it. The bench
        checkout is a post's too: a ref of this job's own there, and no clean-up of the repository on the way (a fetch may start
        one in the background)."""
        if not os.path.isdir(self.clone):
            origin = self.git(self.sw["page_repo"], "remote", "get-url", "origin", what="the page repo has no origin")
            new = self.clone + ".new"
            shutil.rmtree(new, ignore_errors=True)
            who = [("user." + k, dp.git(self.sw["page_repo"], "config", "user." + k)[1].strip()) for k in ("name", "email")]
            self.git(os.path.dirname(self.clone), "clone", "-q", "--no-checkout", "--no-tags", "--single-branch", "--branch",
                     "main", origin, new, timeout=900, what="cannot clone the page repo")
            for k, v in [*who, ("gc.auto", "0"), ("maintenance.auto", "false"), ("pagejob.clone", "true")]:
                self.git(new, "config", k, v or "", what="cannot set up the clone of the page repo")
            os.rename(new, self.clone)
        if dp.git(self.clone, "config", "--local", "pagejob.clone")[1].strip() != "true":
            raise Held("page_clone names a folder that is not the clone this job made")
        for d, folders, names in os.walk(os.path.join(self.clone, ".git")):     # of a git that was killed; nobody else works here
            folders[:] = [f for f in folders if f != "objects"]
            for n in names:
                if n.endswith(".lock"):
                    os.remove(os.path.join(d, n))
        page = self.fetch_page()
        self.git(self.top, "-c", "gc.auto=0", "-c", "maintenance.auto=false", "fetch", "-q", "--no-tags", "--no-write-fetch-head",
                 "--refmap=", "origin", f"+refs/heads/main:{BENCH_REF}", what="cannot fetch the bench's origin/main")
        return dp.rev(self.top, BENCH_REF), page

    def fetch_page(self):
        self.git(self.clone, "fetch", "-q", "--no-tags", "origin", f"+refs/heads/main:{PAGE_REF}",
                 what="cannot fetch the page repo's origin/main")
        return dp.rev(self.clone, PAGE_REF)

    def newest(self, page):
        """The newest commit of a page in the history of `page`, the one people see: the newest that touches dist/."""
        return self.git(self.clone, "log", "-1", "--format=%H", page, "--", "dist", what="cannot read the page's history")

    def records_git(self, *args, stdout=subprocess.PIPE):
        """Only this checkout, never a parent repo. Git's errors can name records."""
        self.step("read records")
        try:
            return subprocess.run(["git", "-C", self.host["records"], "--git-dir=.git", *args],
                                  env=dp.git_env(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL=""),
                                  stdout=stdout, stderr=subprocess.DEVNULL, timeout=300)
        except (OSError, subprocess.TimeoutExpired):
            raise Held("cannot read the records; check page_records and its checkout")

    def read_records(self, selected=None):
        """Select one committed tree, even if somebody commits again while the page is built."""
        if not self.host["records"]:
            return None
        missing = "set page_records to a git checkout with at least one commit"
        where = self.records_git("rev-parse", "--absolute-git-dir")
        if where.returncode:
            raise Held(missing)
        folder = os.fsdecode(where.stdout.rstrip(b"\n"))
        for marker, what in (("rebase-merge", "rebase"), ("rebase-apply/applying", "am"), ("rebase-apply", "rebase or am"),
                             ("REBASE_HEAD", "rebase"), ("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"),
                             ("REVERT_HEAD", "revert"), ("sequencer", "cherry-pick or revert"), ("BISECT_START", "bisect"),
                             ("BISECT_LOG", "bisect")):
            if os.path.exists(os.path.join(folder, marker)):
                raise Held(f"page_records: unfinished {what}")
        try:
            age = time.time() - os.path.getmtime(os.path.join(folder, "index.lock"))
        except FileNotFoundError:
            pass
        else:
            if age > 3600:
                raise Held("page_records has an index.lock older than an hour")
            raise Committing
        head = self.records_git("rev-parse", "--verify", "HEAD^{commit}")
        if head.returncode:
            raise Held(missing)
        records = head.stdout.decode().strip()
        if selected:
            records = selected
        tree = self.records_git("ls-tree", "-rltz", records)
        if tree.returncode:
            raise Held("cannot read the tree in page_records")
        dirs, self.files = set(), set()
        links = modules = large = 0
        for line in tree.stdout.split(b"\0")[:-1]:
            info, path = line.split(b"\t", 1)
            mode, kind, _, size = info.split()
            name = os.fsdecode(path)
            if kind == b"tree":
                if name.startswith("results/raw/") and name.count("/") == 2:        # below it stand names like "a" and "data"
                    dirs.add(os.path.basename(name))
            elif mode == b"120000":
                links += 1
            elif mode == b"160000":
                modules += 1
            elif not size.isdigit():
                raise Held("cannot read a file in page_records")
            else:
                large += int(size) > 50_000_000
                if name not in ("README.md", "FOLDERS.txt"):
                    self.files.add(name)
        problems = [f"{n} {what}{'s' if n != 1 else ''}" for n, what in ((links, "symbolic link"), (modules, "submodule")) if n]
        if large:
            problems.append(f"{large} file{'s' if large != 1 else ''} above 50 MB")
        if not any(n.startswith("results/raw/") for n in self.files):
            problems.append("0 files below results/raw/")
        if problems:
            raise Held("page_records has " + ", ".join(problems))
        names = "|".join(map(re.escape, sorted(dirs, key=len, reverse=True))) or "(?!)"
        self.other = re.compile(r"((?:a folder of )?the other records)|(?<!\w)(?:" + names + r")(?!\w)")
        return records

    def news(self, bench, page, newest, records, good, stale):
        """What there is to build for, in words for the message, or None."""
        log = self.git(self.clone, "log", "--format=%s", page, "--", "dist", what="cannot read the page's history")
        named = next((m[1] for subject in log.splitlines() if (m := NAMES_BENCH.match(subject))), None)
        shown, first = dp.rev(self.top, f"{named}^{{commit}}") if named else None, "the first page of this job"
        if named == "0" * 40:
            first = "the published page was built from an earlier state"
        elif named and not self.is_in(self.top, shown, bench):        # by hand, from a commit that was never pushed
            first = f"the published page names the bench commit {named}, which is not on the bench's origin/main"
        # built since: the published page, and the last good build when no other page came after it
        since = [(shown, newest)]
        if good:
            since.append((good.get("bench"), good.get("page")))
        words = None
        for old_bench, old_page in since:
            if not self.is_in(self.top, old_bench, bench) or not self.is_in(self.clone, old_page, page):
                words = words or first
                continue
            n = self.git(self.top, "rev-list", "--count", f"{old_bench}..{bench}", "--", *READS, *NOT_READ, what="cannot read the bench's history")
            code = dp.git(self.clone, "diff", "--quiet", old_page, page, "--", ".", ":(exclude)dist")[0]
            if n == "0" and code == 0:
                words = None
                break
            words = f"{n} bench commit{'s' * (n != '1')} since {old_bench[:8]}" if n != "0" else ""
            words += (" and " if words and code else "") + (f"the page's code at {page[:8]}" if code else "")
        old = good.get("records")
        changed = records != old
        if changed and records and old and not stale:
            changed = self.records_git("diff", "--quiet", old, records, *RECORD_PATHS).returncode
        if stale or changed:
            words = (words + " and " if words else "") + ("new records of this computer" if records else "without other records")
        return words

    def too_soon(self):
        """Seconds until the page host may be asked for the next build: its gap after the last one, at once after one that failed
        when the one before that did not, and never more builds in 24 hours than fit with that gap."""
        gap, builds = self.host["gap"], self.state.get("builds") or []
        if not gap or not builds:
            return 0
        failed, most = [b["failed"] for b in builds[-2:]], max(1, DAY_S // gap)
        first_after = failed[-1] and failed != [True, True]
        until = [0 if first_after else builds[-1]["at"] + gap, builds[-most]["at"] + DAY_S if len(builds) >= most else 0]
        return max(0, max(until) - time.time())

    # ------------------------------------------------------------ the page host

    def ssh(self, command, limit, **kw):
        """-> (exit or None, stdout, stderr or why)."""
        if "input" not in kw:
            kw = {"stdin": subprocess.DEVNULL, **kw}
        try:
            p = subprocess.run([*SSH, self.host["name"], command], timeout=limit,
                               **{"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, **kw})
        except subprocess.TimeoutExpired as e:
            return None, (e.stdout or b"").decode("utf-8", "replace"), f"no answer in {limit} s"
        except OSError as e:
            return None, "", "ssh did not start" + self.details(str(e), 160)
        return p.returncode, (p.stdout or b"").decode("utf-8", "replace"), short(self.diagnostic(p.stderr.decode("utf-8", "replace")), 160)

    def send(self, path, there, after):
        """The archive at PATH goes into the folder THERE in COPY_LINES pieces, each over a connection of its own. Then the command AFTER reads
        it whole from its input -> (exit or None, why). A piece that came short fails the archive's own checksum."""
        with open(path, "rb") as fh:
            data = fh.read()
        limit, size = copy_limit(path), len(data) // COPY_LINES + 1

        def piece(i):
            return self.ssh(f"umask 077 && mkdir -p {there}/copy && cat > {there}/copy/{i:02}", limit, input=data[i * size:(i + 1) * size])

        with concurrent.futures.ThreadPoolExecutor(COPY_LINES) as lines:
            for rc, _, err in list(lines.map(piece, range(COPY_LINES))):
                if rc != 0:
                    return rc, err
        rc, _, err = self.ssh(f"umask 077 && cat {there}/copy/* | {{ {after}; }}; s=$?; rm -rf {there}/copy; exit $s", limit)
        return rc, err

    def pack_records(self, records):
        """Check the very archive that will be sent. git archive can silently omit files."""
        with open(os.path.join(self.work, "records.tar.gz"), "w+b") as archive:
            if self.records_git("archive", "--format=tar.gz", records, *RECORD_PATHS, stdout=archive).returncode:
                raise Held("cannot pack the records; check the checkout in page_records")
            archive.seek(0)
            missing, extra = self.files.copy(), 0
            with tarfile.open(fileobj=archive, mode="r:gz") as tar:
                for member in tar:
                    if member.isfile() and member.name in missing:
                        missing.remove(member.name)
                    elif not member.isdir():
                        extra += 1
            if missing or extra:
                raise Held(f"page_records archive files: {len(missing)} missing, {extra} extra; check export-ignore")

    def send_records(self, there, earlier=None):
        self.step("send records")
        if earlier and not earlier.still_current(self):
            raise Held("today's inputs moved before the earlier build")
        part = f"{there}/records.part"
        rc, _ = self.send(os.path.join(self.work, "records.tar.gz"), there,
                          f"mkdir {part} && tar -xzf - -C {part} && mv {part} {there}/records")
        if rc != 0:
            raise Held("the records did not reach the page host; the next start tries again")

    def build(self, bench, page, records, earlier=None):
        """Send, build, bring back, compare -> {file: sha256} of the build in <work>/build/dist."""
        tree = os.path.join(self.work, "page")
        self.unpack(page, tree, "tools")
        checks, skipped, problem = dp.page_checks(tree)
        lacks = [f for f in (HOST_SCRIPT, dp.PAGE_CHECK_SKIP) if not os.path.isfile(os.path.join(tree, f))]
        if problem or lacks:
            raise Held(problem or f"the page repo has no {' and no '.join(lacks)}, which the page host needs")
        run = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{page[:9]}-{bench[:9]}"
        folder = self.host["folder"]
        base = '"$HOME"' + folder[1:] if folder.startswith("~") else folder
        there = f"{base}/builds/{run}"
        archive = os.path.join(self.work, "tree.tar.gz")
        self.git(self.clone, "archive", "--format=tar.gz", "-o", archive, page, what="git archive of the page repo failed")
        rc, _, err = self.ssh(f"umask 077 && mkdir -p {base}/builds && mkdir {there} {there}/tree", COPY_LIMIT_S)
        if rc == 0:
            rc, err = self.send(archive, there, f"tar -xzf - -C {there}/tree")
        if rc != 0:
            raise Held(f"the page did not reach the page host (exit {rc}" + (f": {err}" if err else "") + ")")
        if records:
            if earlier:
                self.send_records(there, earlier)
            else:
                self.send_records(there)

        if earlier:
            if not earlier.still_current(self, records_only=True):
                raise Held("today's inputs moved before the earlier build")
            if not earlier.send(self, there):
                raise Held("the earlier state did not reach the page host")

        for c, why in skipped:
            dp.log(f"page check {os.path.splitext(os.path.basename(c))[0]} not run" + (f": {why}" if not self.sensitive() else ""))
        dp.log(f"build {run} on the page host")
        now, builds = int(time.time()), self.state.get("builds") or []
        # counted as failed until its page is out or found unchanged, also when this process is killed meanwhile
        self.save(step="build on the page host", builds=[b for b in builds if now - b["at"] < DAY_S] + [{"at": now, "failed": True}])
        t0 = time.monotonic()
        settings = f"PAGE_BUILD_LIMIT={self.host['limit']} JOBS={self.host['jobs']} " + (f"PAGE_BUILD_QUIET={self.host['quiet']} " if self.host["quiet"] else "")
        # Older page trees have no new_words step. Older callers reject an extra step line.
        has_words = os.path.isfile(os.path.join(tree, "tools", "new_words.py"))
        if has_words:
            settings += "PAGE_BUILD_WORDS_RC=1 "
        code, out, err = self.ssh(f"{settings}bash {there}/tree/{HOST_SCRIPT} {base} {run} {page} {bench}",
                                  HOST_WAITS_S + self.host["limit"])
        self.away = time.monotonic() - t0
        wanted = {"build", "regression_watch", "unit_tests", *(os.path.splitext(os.path.basename(c))[0] for c in checks)}
        if has_words:
            wanted.add("new_words")
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        results, started, unexpected = {}, False, False
        for ln in lines:
            m = STEP.fullmatch(ln)
            if m:
                if m[1] not in wanted or m[1] in results:
                    unexpected = True
                    continue
                results[m[1]] = int(m[2])
                detail = f" ({m[4]})" if m[4] and not self.sensitive() else ""
                self.row["page"] = self.row.get("page", "page host: ") + f"{m[1]} {m[2]} {m[3]}s{detail}; "
            else:
                if not self.sensitive():
                    dp.log(f"  page host | {self.clean(ln)}")
                m = re.match(r"host-build start \S+ waited=(\d+)", ln)
                if m:
                    started, self.queued = True, int(m[1])
        started = started or bool(results)
        self.save(builds=self.state["builds"][:-1] + ([{"at": now + self.queued, "failed": True}] if started else []))
        skipped = [(c, "see nightly-skip.json") for c, _ in skipped] if self.sensitive() else skipped
        self.row["page"] = self.row.get("page", "").rstrip("; ") + dp.skip_text(skipped)
        self.built = bool(results) or code in (124, 137)        # the same two commits would give the same again
        end = END.fullmatch(lines[-1]) if lines else None
        if earlier and (not out.endswith("\n") or sum(bool(END.fullmatch(line)) for line in lines) != 1):
            end = None
        if not end or (end[1], end[3], end[4]) != (run, page, bench):
            said = next((ln for ln in reversed(lines) if ln.startswith("host-build error: ")), "").removeprefix("host-build error: ")
            if said.startswith("held_rows:"):
                reason = re.match(r"held_rows: \d+ of the listed records are neither in the bench nor in a second folder", said)
                said = reason[0] if reason else "held_rows: check the listed records"
            elif self.sensitive():
                said = ""
            if code in HOST_BUSY:
                why_busy = {73: "too little disk space", 74: "the host is not free", 75: "another build runs there"}
                raise Held("waits for the host: " + (said or why_busy[code]))
            raise Held("no end mark from the page host: " + (
                said or
                ((err or "ssh did not finish") if code is None else
                 f"exit {code}, {HOST_EXIT.get(code, 'the run was cut short')}" + (f" ({err})" if err else ""))))

        self.step("copy back")
        failed = [n for n, rc in results.items() if rc != 0]
        listed, why = self.bring_back(there, end[5]) if results.get("build") == 0 else ({}, "the build failed")
        if failed:                                  # brought back all the same: its files are here for a person to read
            name = os.path.splitext(os.path.basename(dp.PAGE_INDEPENDENT))[0]
            mark = f"log {name} | "
            first = (f" ({dp.first_wrong(ln.removeprefix(mark) for ln in lines if ln.startswith(mark))})"
                     if name in failed and not self.sensitive() else "")
            self.failed_run = run
            raise Held(f"failed on the page host: {', '.join(failed)}{first}")
        if code != 0 or end[2] != "0":
            raise Held(f"the page host's run ended with exit {code}, rc={end[2]}")
        if unexpected or set(results) != wanted:
            missing = sorted(wanted - set(results))
            raise Held("the steps that ran there are not the page repo's" +
                       (": " + ", ".join(missing) if missing else " (extra or repeated step)"))
        if why:
            raise Held(why)
        self.checks = [n for n in results if n != "build"]
        return listed

    def bring_back(self, there, listed_sha):
        """-> ({file: sha256} as the host lists them, None or why the build cannot be used)."""
        archive, got = os.path.join(self.work, "build.tar.gz"), os.path.join(self.work, "build")
        for tries in range(BACK_TRIES):
            if tries:
                time.sleep(BACK_WAIT_S)
            with open(archive, "wb") as fh:
                rc, _, err = self.ssh(f"tar -czf - -C {there} dist dist.sha256 checks", BACK_LIMIT_S, stdout=fh)
            if rc == 0:
                break
        else:
            return {}, f"the build did not come back from the page host in {BACK_TRIES} tries (exit {rc}: {err})"
        try:
            with tarfile.open(archive) as tar:
                tar.extractall(got, filter="data")
            with open(os.path.join(got, "dist.sha256"), "rb") as fh:
                text = fh.read()
            listed = {name: sha for sha, name in re.findall(r"^([0-9a-f]{64})  (.+)$", text.decode("utf-8"), re.M)}
            have = sums(os.path.join(got, "dist"))
        except (OSError, ValueError, tarfile.TarError) as e:
            return {}, "the build that came back is unreadable" + self.details(f"{type(e).__name__}: {e}", 160)
        if hashlib.sha256(text).hexdigest() != listed_sha:
            return {}, "the sha256 list that came back is not the one the end mark names"
        wrong = sorted(n for n in set(listed) | set(have) if listed.get(n) != have.get(n))
        if wrong:
            return {}, "a returned file differs from the page host's sha256 list" + (
                "" if self.sensitive() else ": " + ", ".join(wrong[:4]))
        lacks = sorted(set(dp.PAGE_DATA) - set(have))
        if lacks:
            return {}, f"the build that came back lacks {', '.join(lacks)}"
        # render_check looks for the account and the home folder of the machine it runs on: this machine's are looked for here
        with open(os.path.join(got, "dist", "index.html"), "rb") as fh:
            index = fh.read()
        if any(w and w.encode() in index for w in (getpass.getuser(), os.path.expanduser("~"))):
            return {}, "the page names this machine's account or home folder"
        return listed, None

    def words_digest(self, words):
        try:
            if not stat.S_ISDIR(os.lstat(os.path.dirname(words)).st_mode):
                raise OSError
            if not stat.S_ISREG(os.lstat(words).st_mode):
                raise OSError
            digest = hashlib.sha256()
            with open(words, encoding="utf-8", newline="") as fh:
                for part in iter(lambda: fh.read(65536), ""):
                    digest.update(part.encode("utf-8"))
            return digest.digest()
        except OSError:
            raise Held("the build came back without checks/new_words.txt as a regular file for the last look") from None
        except UnicodeError:
            raise Held("checks/new_words.txt is not UTF-8") from None

    def look_process(self, words, out):
        """Keep a bounded transcript and stop the process group before returning."""
        command = [self.host["last_look"], words]
        try:
            p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, start_new_session=True)
        except OSError:
            out.write(b"The last look could not start.\n")
            return 126
        deadline = time.monotonic() + LOOK_LIMIT_S
        remaining = LOOK_OUTPUT_LIMIT
        try:
            with selectors.DefaultSelector() as streams:
                streams.register(p.stdout, selectors.EVENT_READ)
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0 or not streams.select(left):
                        raise subprocess.TimeoutExpired(command, LOOK_LIMIT_S)
                    data = os.read(p.stdout.fileno(), min(65536, remaining + 1))
                    if not data:
                        break
                    if len(data) > remaining:
                        raise Held("the last look wrote more than 1 MiB (see last_look.txt in the job's work folder)")
                    out.write(data)
                    remaining -= len(data)
            return p.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            out.write(f"\nThe last look ran out of time after {LOOK_LIMIT_S} seconds.\n".encode())
            return 124
        finally:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                # macOS can report EPERM for a group of zombies. The leader
                # may also have exited with live children still in the group.
                try:
                    p.kill()
                    rows = subprocess.check_output(["/bin/ps", "-axo", "pid=,pgid=,stat="], timeout=5, text=True)
                    for line in rows.splitlines():
                        pid, group, state = line.split()
                        if int(group) == p.pid and not state.startswith("Z"):
                            try:
                                if os.getpgid(int(pid)) == p.pid:
                                    os.kill(int(pid), signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                except (OSError, ValueError, subprocess.SubprocessError):
                    raise Held("could not stop the last look process group") from None
            finally:
                p.stdout.close()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    raise Held("could not stop the last look") from None

    def build_id(self, listed):
        """The compared build in the work folder in one number: its files and the words for the last look."""
        words = os.path.join(self.work, "build", "checks", "new_words.txt")
        words = self.words_digest(words).hex() if self.host.get("last_look") else None
        return hashlib.sha256(json.dumps([sorted(listed.items()), words]).encode()).hexdigest()

    def kept_build(self, whole):
        """The files of the build that came back before, when it lies here as it was compared."""
        if not whole:
            return None
        build = os.path.join(self.work, "build")
        dist = os.path.join(build, "dist")
        try:
            if not all(stat.S_ISDIR(os.lstat(p).st_mode) for p in (self.work, build, dist)):
                return None
            listed = sums(dist, regular=True)
            if self.build_id(listed) != whole["id"]:
                return None
        except (Held, OSError):
            return None
        self.whole, self.checks = whole, whole["checks"]
        return listed

    def look_id(self):
        program = self.host["last_look"]
        try:
            info = os.stat(program)
        except OSError:
            raise Held("cannot identify the last look program") from None
        # The program need only be executable. Do not copy its path to state.
        return path_id(json.dumps([program, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]))

    def last_look(self, listed):
        self.step("last look")
        words = os.path.join(self.work, "build", "checks", "new_words.txt")
        if self.build_id(listed) != self.whole["id"]:
            raise Held("checks/new_words.txt changed before the last look")
        program = self.look_id()
        try:
            with open(os.path.join(self.work, "last_look.txt"), "wb", opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW, 0o600)) as out:
                code = self.look_process(words, out)
        except OSError:
            raise Held("cannot capture the last look in the job's work folder") from None
        if code:
            raise Held(f"the last look stopped the page (exit {code}); what it found is in last_look.txt of the job's work folder")
        try:
            unchanged = self.build_id(listed) == self.whole["id"]
        except Held:
            unchanged = False
        if not unchanged:
            raise Held("the last look changed or removed checks/new_words.txt")
        if self.look_id() != program:
            raise Held("page_last_look changed during the last look")
        return program

    # ------------------------------------------------------------ commit, push, publish

    def unpack(self, commit, folder, *paths):
        """The commit's own files, out of the repository."""
        archive = folder + ".tar"
        self.git(self.clone, "archive", "--format=tar", "-o", archive, commit, *paths, what=f"cannot read {commit[:8]} of the page repo")
        shutil.rmtree(folder, ignore_errors=True)
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")
        os.remove(archive)

    def retired_dist(self, page, listed):
        previous = self.state.get("good") or {}
        if not previous.get("records") or not self.is_in(self.clone, previous.get("commit") or previous.get("page"), page):
            return []
        tracked = self.git(self.clone, "ls-tree", "-r", "--name-only", "-z", page, "--", "dist",
                           what="cannot read the preceding page's file list")
        generated = previous.get("generated")
        return [path for path in tracked.split("\0") if path.startswith("dist/") and path[5:] not in listed
                and (generated is None or path_id(path[5:]) in generated)]

    def commit(self, bench, page, listed, words, earlier=False):
        """The listed files over `page`'s own -> the new commit, or None when the page repo has them already."""
        index, build = os.path.join(self.work, "index"), os.path.join(self.work, "build")
        what = "cannot make the page commit"
        self.git(self.clone, "read-tree", page, index=index, what=what)
        retired = self.retired_dist(page, listed)
        if retired:
            self.git(self.clone, "update-index", "--force-remove", "--", *retired, index=index, what=what)
        self.git(build, f"--git-dir={os.path.join(self.clone, '.git')}", "--work-tree=.", "add", "-f", "--",
                 *(f"dist/{n}" for n in sorted(listed)), index=index, what=what)
        if dp.git(self.clone, "diff", "--cached", "--quiet", page, index=index)[0] == 0:
            if retired:
                raise Held("the page commit still contains files absent from the new build")
            return None
        old = dp.git(self.clone, "show", f"{page}:dist/cells.csv")
        with open(os.path.join(build, "dist", "cells.csv")) as fh:
            new_cells = fh.read()
        before, after = dp.csv_rows(old[1] if old[0] == 0 else ""), dp.csv_rows(new_cells)
        numbers = dp.number_changes(old[1], new_cells) if old[0] == 0 and not self.sensitive() else None
        msg = (f"dist: the page from the bench at {bench[:8]} — {words}; `cells.csv` {len(after - before)} rows added, "
               f"{len(before - after)} removed ({len(after)} rows)" + (f"; {numbers}" if numbers else "")
               + f"; checks: {', '.join(self.checks)} PASS\n")
        if earlier:
            # The null object leaves the ordinary job without a complete-page baseline.
            # Keep the actual source in the subject and in the recorded build.
            detail = self.clean(msg.partition(" — ")[2])
            msg = f"dist: earlier page at bench {bench} (refresh from the bench at {'0' * 40}) — {detail}"
        msg_file = os.path.join(self.work, "message.txt")
        with open(msg_file, "w") as fh:
            fh.write(msg if earlier else self.clean(msg))
        sha, why = dp.make_index_commit(self.clone, index, page, msg_file)
        if not sha:
            raise Held(what + (f": {why}" if not self.sensitive() else ""))
        self.unpack(sha, os.path.join(self.work, "page"))
        if any(os.path.lexists(os.path.join(self.work, "page", n)) for n in retired):
            raise Held("the page commit still contains files absent from the new build")
        wrong = differ(os.path.join(self.work, "page", "dist"), listed)
        if wrong:
            raise Held("the page commit does not hold the compared build" +
                       ("" if self.sensitive() else ": " + ", ".join(wrong[:4])))
        return sha

    def publish(self, sha, listed, newest):
        """Upload from <work>/page, the files of the commit `sha`, while `newest` is still the newest page on origin/main: somebody
        may have pushed and published a newer one since, above all while this step waited for a timing run."""
        self.step("publish")
        there = self.newest(self.fetch_page()) if self.sw["publish"] else newest
        if there != newest:
            self.row["publish"] = f"not published: {there[:8]} is a newer page on origin/main"
            dp.log(self.clean(self.row["publish"]))
            self.save(publish=None)
            return
        folder = os.path.join(self.work, "page")
        wrong = differ(os.path.join(folder, "dist"), listed)
        if wrong:
            raise Held("not published: a file of the page commit changed on this machine" +
                       ("" if self.sensitive() else ": " + ", ".join(wrong[:4])))
        self.row["publish"] = dp.publish(folder, True, self.sw["publish"], clean=self.diagnostic)
        dp.log(self.clean(self.row["publish"]))
        if self.sw["publish"]:
            if not self.row["publish"].startswith("published"):
                self.save(publish={"commit": sha, "failed": time.time()})
                raise Held(self.row["publish"])
            self.save(publish=None)

    # ------------------------------------------------------------ one run

    def pushed(self, build):
        """The proposed commit reached main, possibly just before the job was cut off."""
        self.state["builds"][-1]["failed"] = False
        pending = {"commit": build["commit"]} if build.pop("publish") else None
        self.save(good=build, local=None, pushing=None, held=None, publish=pending)

    def prepare_work(self, keep=False, publishing=False):
        if keep and os.path.isdir(self.work) and not os.path.islink(self.work):
            # A killed commit can leave a corrupt index or its lock. Keep the
            # transcript until another look, even if an older upload is due.
            for entry in os.scandir(self.work):
                if entry.name == "build" or (publishing and entry.name == "last_look.txt"):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                else:
                    os.unlink(entry.path)
            return
        # An interrupted replacement can return identical bytes with failed checks.
        # Retire the old result before any other build can occupy this folder.
        if (self.state.get("held") or {}).get("whole"):
            self.save(held=None)
        shutil.rmtree(self.work, ignore_errors=True)
        os.makedirs(self.work, mode=0o700)

    def run(self, again, earlier=None):
        """-> what was done, in a few words."""
        if earlier:
            bench, page, records = earlier.current
            if records:
                self.read_records(records)
        else:
            records = self.read_records()
            self.step("fetch")
            bench, page = self.fetch()
        newest = self.newest(page)
        pushing = self.state.get("pushing")
        if pushing and pushing["commit"] == newest:
            self.pushed(pushing)
        good = self.state.get("good") or {}
        # A build with no commit matched the page it was built on.
        same = good["commit"] == newest if good.get("commit") else self.is_in(self.clone, newest, good.get("page"))
        other_on_main = good.get("records") and self.is_in(self.clone, good.get("commit") or good.get("page"), page)
        if not same:
            good = {}                              # another page was put on main
        local = self.state.get("local")
        other_published = local and local.get("records") and local.get("published")
        if self.host["records"] is None and (other_on_main or other_published):
            raise Held("the last page had other records, and page_records names none: set it again, or write false to go on without them")
        left = self.state.get("publish")
        local_retry = (left and local and left["commit"] == local.get("commit")
                       and local["page"] == page and not self.sw["push_page"])
        if local_retry:
            good = local
        elif left and newest != left["commit"]:
            self.save(publish=None)
            left = None
        stale = (left and good.get("records") != records) or (not records and (other_on_main or other_published))
        unreviewed = left and self.host.get("last_look") and good.get("looked") != self.look_id()
        retry = left and not stale and not unreviewed and self.sw["publish"] and (again or time.time() - left.get("failed", 0) >= RETRY_S)
        if retry:
            self.prepare_work(keep=bool((self.state.get("held") or {}).get("whole")), publishing=True)
            if records:
                self.pack_records(records)
            target = left["commit"]
            source = "committed locally" if local_retry else "pushed before"
            dp.log(f"publishing {target[:8]}, which was {source}")
            self.unpack(target, os.path.join(self.work, "page"))
            self.publish(target, sums(os.path.join(self.work, "page", "dist")), newest)
            self.ledger(page=f"{target[:8]}, {source}")
            self.row = {"started": self.row["started"]}
            bench, page = self.fetch()
            current = self.newest(page)
            if newest != current:
                newest, good = current, {}
        if earlier:
            if not earlier.matches(bench, page, records):
                raise Held("today's inputs moved before the earlier build")
            bench, records = earlier.bench, self.read_records(earlier.records)
            retry = False  # the previous upload used the newest records archive
        inputs = {"bench": bench, "page": page}
        if records:
            inputs["records"] = records
        if not self.sw["push_page"] and local and local["page"] == page and not stale:
            good = local
        words = self.news(bench, page, newest, records, good, stale)
        if earlier and not words:
            words = "an earlier state selected by the page host"
        if not words and unreviewed and self.sw["publish"]:
            words = "a last look before publication"
        if not words:
            if self.sw["publish"] and self.state.get("publish"):
                return f"nothing new; the publication of {self.state['publish']['commit'][:8]} is tried again later"
            self.save(trouble=None, held=None)
            return "nothing new"
        held, soon = self.state.get("held") or {}, self.too_soon()
        same = all(held.get(k) == inputs.get(k) for k in ("bench", "page", "records"))
        kept = self.kept_build(held.get("whole")) if same else None
        if not again and not kept and same and time.time() - held["at"] < RETRY_S:
            raise Held(held["why"])
        if not again and not kept and soon:
            dp.log(f"{words}: the page host is asked for the next build in {math.ceil(soon / 60)} min")
            if held:
                raise Held(held["why"])
            if not self.state["builds"][-1]["failed"] and not self.state.get("publish"):
                self.save(trouble=None)             # the last page is out, the next one only waits for its time
            return "waits for the next build"
        if kept:
            self.prepare_work(keep=True)
            dp.log(f"{words}: the build that came back before is used again (bench {bench[:8]}, page {page[:8]})")
        else:
            if not retry or held.get("whole"):
                self.prepare_work()
                if records:
                    self.pack_records(records)
            dp.log(f"building: {words} (bench {bench[:8]}, page {page[:8]})")
            self.step("send")
        try:
            if earlier:
                if not earlier.still_current(self):
                    raise Held("today's inputs moved before the earlier build")
                listed = self.build(bench, page, records, earlier)
            else:
                listed = kept or self.build(bench, page, records)
            with open(os.path.join(self.work, "build", "dist", "index.html"), "rb") as index:
                notices = CUTOFF_NOTICE.findall(index.read())
            if notices != ([earlier.notice().encode()] if earlier else []):
                raise Held("the page does not have the expected cutoff notice")
            if not kept:
                self.whole = {"id": self.build_id(listed), "checks": self.checks}
            looked = self.last_look(listed) if self.host.get("last_look") else None
            self.step("commit")
            if earlier:
                sha = self.commit(bench, page, listed, words, earlier=True)
            else:
                sha = self.commit(bench, page, listed, words)
            build = {**inputs, "commit": sha}
            if earlier:
                # The dist commit carries the page source in its history. Do not
                # present this partial page as a completed build for news().
                build.update(page=None, commit=sha or newest)
            if looked:
                build["looked"] = looked
            if records:
                build["generated"] = sorted(path_id(n) for n in listed)
            if sha:
                self.row["page_commit"] = sha
                if self.sw["push_page"]:
                    self.save(pushing=dict(build, publish=self.sw["publish"]))
                self.step("push")
                if earlier:
                    dp.log(f"pushing earlier page {sha}")
                self.row["push_page"] = dp.push(self.clone, sha, {sha}, self.sw["push_page"], "page")
                if self.sw["push_page"] and not self.row["push_page"].startswith("pushed"):
                    if self.sensitive():
                        self.row["push_page"] = "page push failed; check the page repository"
                    dp.log(self.clean(self.row["push_page"]))
                    raise Held(self.row["push_page"])       # another commit on the page repo: the next start builds on it
                dp.log(self.clean(self.row["push_page"]))
        except Held as e:
            if earlier:
                self.whole = None  # An ordinary retry must render without the cutoff.
            if self.built or kept:
                held = {**inputs, "at": time.time(), "why": self.clean(str(e)), "whole": self.whole}
                if self.failed_run and not earlier:
                    held["run"] = self.failed_run
                self.save(held=held)
            raise
        if sha and self.sw["push_page"]:
            self.pushed(self.state["pushing"])
        else:
            self.state["builds"][-1]["failed"] = False
            if sha:
                if self.sw["publish"]:
                    self.save(local=dict(build, published=True), held=None, publish={"commit": sha})
                else:
                    self.save(local=build, held=None)
            else:
                self.save(good=build, local=None, held=None)
        if not sha and (stale or unreviewed) and self.sw["publish"]:
            self.unpack(newest, os.path.join(self.work, "page"))
            self.publish(newest, listed, newest)
        if sha:
            self.publish(sha, listed, sha if self.sw["push_page"] else newest)
        took = time.monotonic() - self.began
        note = (f"{words}; {took:.0f} s: {self.away:.0f} s on the page host" + (f" ({self.queued} s of it in line)" if self.queued else "")
                + f", {self.waited:.0f} s waiting for timing runs, {took - self.away - self.waited:.0f} s of work here")
        if sha or self.state.get("trouble"):
            self.ledger(note=note + ("" if sha else "; unchanged: the page repo has this build already"))
        self.save(trouble=None)
        if earlier and sha and self.row.get("publish", "").startswith("published "):
            dp.log("the earlier page was published")
        return note


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    ap.add_argument("--earlier", metavar="FILE", help="use --earlier search < failed.log to find a selection, or --earlier FILE to build it")
    ap.add_argument("--switch", help=f"the switch file (default: <checkout>/{dp.SWITCH_REL})")
    ap.add_argument("--again", action="store_true", help="by hand: do not wait the hour after a build that failed, nor for the gap between two builds")
    ap.add_argument("--checkout", default=ROOT, help="the bench checkout whose keys, switch and logs are used (default: this one)")
    args = ap.parse_args(argv)
    earlier_requested = args.earlier is not None
    top = os.path.realpath(args.checkout)
    try:
        sw = dp.load_switch(args.switch or os.path.join(top, dp.SWITCH_REL))
    except dp.Usage as e:
        print(f"page_job: {e}", file=sys.stderr)
        return 2
    host, why = dp.page_host(top)
    if earlier_requested and (not host or not sw["page_repo"] or not sw["push_page"] or not sw["publish"]):
        print("page held: the earlier build needs the page host, push and publication enabled", file=sys.stderr)
        return 1
    if not host and not why:
        dp.log(f"page job: no page host in {dp.LOCAL_PATHS_REL}, a post builds the page itself")
        return 0
    if why or not sw["page_repo"]:
        why = why or f"the switch names no page repo ({switches.why_off(args.switch or os.path.join(top, dp.SWITCH_REL), 'page_repo')})"
        dp.log(f"page held: {why}")
        Job(top, host, sw).say(why)
        return 1
    try:
        if earlier_requested:
            lock = open(host["clone"] + ".lock", "r+")
        else:
            os.makedirs(os.path.dirname(host["clone"]), exist_ok=True)
            lock = open(host["clone"] + ".lock", "a+")
    except OSError:
        if earlier_requested:
            print("page held: cannot use the page job lock", file=sys.stderr)
            return 1
        return lock_held(Job(top, host, sw))
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if earlier_requested:
                print("page held: another page job runs", file=sys.stderr)
                return 1
            dp.log("page job: another one runs")
            return 0
        except OSError:
            if earlier_requested:
                print("page held: cannot use the page job lock", file=sys.stderr)
                return 1
            return lock_held(Job(top, host, sw))
        if earlier_requested:
            import page_night

            job = Job(top, host, sw)
            earlier = page_night.prepare(job, args.earlier)
            return earlier if isinstance(earlier, int) else run_locked(job, args.again, earlier)
        return run_locked(Job(top, host, sw), args.again)


def lock_held(job):
    why = "cannot use the page job lock; check the page_clone parent and lock file"
    dp.log(f"page held: {why}")
    job.say(why)
    return 1


def run_locked(job, again, earlier=None):
    if job.state.get("step"):
        job.say(f"the page job before this one was cut off at: {job.state['step']}; it starts again")
    try:
        if earlier:
            dp.log("page job: " + job.run(again, earlier))
        else:
            dp.log("page job: " + job.run(again))
        code = 0
    except Committing:
        code = 0
    except Held as e:
        why = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "<address>", job.clean(str(e)).replace(job.host["name"], "<page host>"))
        dp.log(f"page held: {why}")
        job.say(why)
        code = 1
    except Exception as e:  # noqa: BLE001 — the ledger must say what stopped the job
        at = traceback.extract_tb(e.__traceback__)[-1]
        detail = f"error: {type(e).__name__} at {os.path.basename(at.filename)}:{at.lineno}" + job.details(str(e), 200)
        dp.log(detail if job.sensitive() else "error:\n" + job.clean(traceback.format_exc()))
        job.say(detail)
        code = 1
    job.save(step=None)
    if not code and not (job.state.get("held") or {}).get("whole"):
        shutil.rmtree(job.work, ignore_errors=True)     # what was held stays for a person until the next run
    return code


if __name__ == "__main__":
    sys.exit(main())
