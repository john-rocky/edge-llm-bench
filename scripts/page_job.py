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
it changes. After a build that failed it waits for a new commit or an hour; when no build came about (the host away, busy, kept
quiet), the next start tries again.

Exit codes: 0 the page is up to date, went out as far as the switches say, or waits for its time; 1 held (the ledger says why); 2 usage.
"""
import argparse
import fcntl
import getpass
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import dashboard_post as dp  # noqa: E402
import switches  # noqa: E402
from session_check import short  # noqa: E402

STATE_NAME = "page-job.json"
ROW_NAME = "page job"           # the ledger's dirs column
# what the page's build and checks read of the bench; the records and the summary are under results/
READS = ("results", "models", "matrices", "prompts", "devices", "ops/dashboard-v1", "ops/beside-pins.json",
         "environment.lock.json", "android/engine-pins.json", "windows/engine-pins.json",
         "scripts/data/version_moves.json",
         *(f"scripts/{n}.py" for n in ("bench_common", "build_summary", "changed", "model_bits", "model_files", "model_list",
                                       "regression_rule", "regression_watch", "render_dashboard", "render_dashboard_html",
                                       "render_leaderboard", "validate_cells")))
# the subject of a commit of a built page, by this job, a post or a person
NAMES_BENCH = re.compile(r"^dist: .*?\bfrom the bench at ([0-9a-f]{7,40})\b")
BENCH_REF, PAGE_REF = "refs/page-job/main", "refs/remotes/origin/main"      # the job's own ref in the bench checkout
RETRY_S = 3600                  # after a build that failed
DAY_S = 86400
POLL_S = 1.0                    # between two looks at the timing run's file
HOST_SCRIPT = "tools/host_build.sh"
HOST_WAITS_S = 6300             # beside the build itself: an hour in line there, half an hour of waits for the load, and some more
COPY_LIMIT_S = 120              # for one copy to or from the host
RECORD_PATHS = ("--", ".", ":(top,exclude)README.md", ":(top,exclude)FOLDERS.txt")
SSH = ("ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30",
       "-o", "ServerAliveCountMax=4", "-o", "ControlPath=none")
END = re.compile(r"host-build end (\S+) rc=(\d+) page=([0-9a-f]{40}) bench=([0-9a-f]{40}) list=([0-9a-f]{64})")
STEP = re.compile(r"rc (\S+) (\d+) ([0-9.]+)(?: (.+))?")
HOST_EXIT = {124: "the build ran out of time there", 137: "the build was killed there",
             255: "ssh to the page host failed or was cut"}
HOST_BUSY = (73, 74, 75)        # nothing was built: too little disk, not free after its waits, another build there


class Committing(Exception):
    """The next start will look again."""


class Held(Exception):
    """What holds the page."""


def timing_run(path):
    """Whether a timing run uses this computer: the file holds a line, and the process the line names ("pid N"), if it
    names one, lives. The evening sends read the same key the same way."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            line = fh.read(4096).strip()
    except (OSError, TypeError):
        return False
    pid = re.search(r"\bpid[ =](\d+)\b", line)
    if pid:
        try:
            os.kill(int(pid[1]), 0)
        except (ProcessLookupError, OverflowError):
            return False
        except OSError:
            pass                # it lives, another user's
    return bool(line)


def sums(folder):
    """{path below the folder: sha256} of its files."""
    out = {}
    for d, _, names in os.walk(folder):
        for n in names:
            with open(os.path.join(d, n), "rb") as fh:
                out[os.path.relpath(os.path.join(d, n), folder)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def differ(folder, listed):
    """The files of the list that are not in the folder with the listed bytes."""
    have = sums(folder)
    return sorted(n for n in listed if have.get(n) != listed[n])


class Job:
    def __init__(self, top, host, sw):
        self.top, self.host, self.sw = top, host, sw
        self.other = None
        self.clone = host["clone"] if host else ""
        self.work = self.clone + ".work"            # emptied before a build or a publication retry
        self.began, self.waited, self.away, self.queued = time.monotonic(), 0.0, 0.0, 0
        self.row, self.built = {"started": dp.now_text()}, False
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
        if len({re.sub(r"\d+(?:\.\d+)?", "#", w) for w in (old["why"], why)}) > 1 or self.row.get("push_page", "").startswith("pushed"):
            self.ledger(note=f"page held: {why}")
        self.save(trouble={"why": why, "since": old["since"]})

    def ledger(self, **cols):
        row = {**self.row, **cols}
        dp.write_ledger(self.top, {"ended": dp.now_text(), "dirs": ROW_NAME, **{k: self.clean(v) for k, v in row.items()}})

    def git(self, repo, *args, what, **kw):
        rc, out = dp.git(repo, *args, **kw)
        if rc != 0:
            raise Held(f"{what} ({short(self.clean(out), 160)})")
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

    def read_records(self):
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
        if named and not self.is_in(self.top, shown, bench):        # by hand, from a commit that was never pushed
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
            n = self.git(self.top, "rev-list", "--count", f"{old_bench}..{bench}", "--", *READS, what="cannot read the bench's history")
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
        try:
            p = subprocess.run([*SSH, self.host["name"], command], timeout=limit,
                               **{"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, **kw})
        except subprocess.TimeoutExpired as e:
            return None, (e.stdout or b"").decode("utf-8", "replace"), f"no answer in {limit} s"
        except OSError as e:
            return None, "", f"ssh did not start ({e})"
        return p.returncode, (p.stdout or b"").decode("utf-8", "replace"), short(self.clean(p.stderr.decode("utf-8", "replace")), 160)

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

    def send_records(self, there):
        with open(os.path.join(self.work, "records.tar.gz"), "rb") as archive:
            self.step("send records")
            part = f"{there}/records.part"
            rc, _, _ = self.ssh(f"umask 077 && mkdir {part} && tar -xzf - -C {part} && mv {part} {there}/records",
                                COPY_LIMIT_S, stdin=archive)
        if rc != 0:
            raise Held("the records did not reach the page host; the next start tries again")

    def build(self, bench, page, records):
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
        with open(archive, "rb") as fh:
            rc, _, err = self.ssh(f"umask 077 && mkdir -p {base}/builds && mkdir {there} {there}/tree && "
                                  f"tar -xzf - -C {there}/tree", COPY_LIMIT_S, stdin=fh)
        if rc != 0:
            raise Held(f"the page did not reach the page host (exit {rc}: {err})")
        if records:
            self.send_records(there)

        for c, why in skipped:
            dp.log(self.clean(f"page check {os.path.splitext(os.path.basename(c))[0]} not run: {why}"))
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
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        results, started = {}, False
        for ln in lines:
            m = STEP.fullmatch(ln)
            if m:
                results[m[1]] = int(m[2])
                self.row["page"] = (self.row.get("page", "page host: ") + f"{m[1]} {m[2]} {m[3]}s" + (f" ({m[4]})" if m[4] else "") + "; ")
            else:
                dp.log(f"  page host | {self.clean(ln)}")
                m = re.match(r"host-build start \S+ waited=(\d+)", ln)
                if m:
                    started, self.queued = True, int(m[1])
        started = started or bool(results)
        self.save(builds=self.state["builds"][:-1] + ([{"at": now + self.queued, "failed": True}] if started else []))
        self.row["page"] = self.row.get("page", "").rstrip("; ") + dp.skip_text(skipped)
        self.built = bool(results) or code in (124, 137)        # the same two commits would give the same again
        end = END.fullmatch(lines[-1]) if lines else None
        if not end or (end[1], end[3], end[4]) != (run, page, bench):
            said = next((ln for ln in reversed(lines) if ln.startswith("host-build error: ")), "").removeprefix("host-build error: ")
            if said.startswith("held_rows:"):
                reason = re.match(r"held_rows: .*?neither in the bench nor in a second folder", said)
                said = reason[0] if reason else "held_rows: check the listed records"
            if code in HOST_BUSY:
                raise Held("waits for the host: " + (said or "another build runs there"))
            raise Held("no end mark from the page host: " + (
                said or
                (err if code is None else f"exit {code}, {HOST_EXIT.get(code, 'the run was cut short')}" + (f" ({err})" if err else ""))))

        self.step("copy back")
        failed = [n for n, rc in results.items() if rc != 0]
        listed, why = self.bring_back(there, end[5]) if results.get("build") == 0 else ({}, "the build failed")
        if failed:                                  # brought back all the same: its files are here for a person to read
            name = os.path.splitext(os.path.basename(dp.PAGE_INDEPENDENT))[0]
            mark = f"log {name} | "
            first = f" ({dp.first_wrong(self.clean(ln.removeprefix(mark)) for ln in lines if ln.startswith(mark))})" if name in failed else ""
            raise Held(f"failed on the page host: {', '.join(failed)}{first}")
        if code != 0 or end[2] != "0":
            raise Held(f"the page host's run ended with exit {code}, rc={end[2]}")
        wanted = {"build", "regression_watch", "unit_tests", *(os.path.splitext(os.path.basename(c))[0] for c in checks)}
        if has_words:
            wanted.add("new_words")
        if set(results) != wanted:
            raise Held("the steps that ran there are not the page repo's: " + ", ".join(sorted(wanted ^ set(results))))
        if why:
            raise Held(why)
        self.checks = [n for n in results if n != "build"]
        return listed

    def bring_back(self, there, listed_sha):
        """-> ({file: sha256} as the host lists them, None or why the build cannot be used)."""
        archive, got = os.path.join(self.work, "build.tar.gz"), os.path.join(self.work, "build")
        with open(archive, "wb") as fh:
            rc, _, err = self.ssh(f"tar -czf - -C {there} dist dist.sha256 checks", COPY_LIMIT_S, stdout=fh)
        if rc != 0:
            return {}, f"the build did not come back from the page host (exit {rc}: {err})"
        try:
            with tarfile.open(archive) as tar:
                tar.extractall(got, filter="data")
            with open(os.path.join(got, "dist.sha256"), "rb") as fh:
                text = fh.read()
            listed = {name: sha for sha, name in re.findall(r"^([0-9a-f]{64})  (.+)$", text.decode("utf-8"), re.M)}
            have = sums(os.path.join(got, "dist"))
        except (OSError, ValueError, tarfile.TarError) as e:
            return {}, f"the build that came back is unreadable ({type(e).__name__}: {short(self.clean(str(e)), 160)})"
        if hashlib.sha256(text).hexdigest() != listed_sha:
            return {}, "the sha256 list that came back is not the one the end mark names"
        wrong = sorted(n for n in set(listed) | set(have) if listed.get(n) != have.get(n))
        if wrong:
            return {}, f"a returned file differs from the page host's sha256 list: {', '.join(wrong[:4])}"
        lacks = sorted(set(dp.PAGE_DATA) - set(have))
        if lacks:
            return {}, f"the build that came back lacks {', '.join(lacks)}"
        # render_check looks for the account and the home folder of the machine it runs on: this machine's are looked for here
        with open(os.path.join(got, "dist", "index.html"), "rb") as fh:
            index = fh.read()
        if any(w and w.encode() in index for w in (getpass.getuser(), os.path.expanduser("~"))):
            return {}, "the page names this machine's account or home folder"
        return listed, None

    def last_look(self):
        self.step("last look")
        words = os.path.join(self.work, "build", "checks", "new_words.txt")
        if not os.path.isfile(words):
            raise Held("the build came back without checks/new_words.txt for the last look")
        try:
            with open(os.path.join(self.work, "last_look.txt"), "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
                try:
                    code = subprocess.run([self.host["last_look"], words], stdin=subprocess.DEVNULL,
                                          stdout=out, stderr=subprocess.STDOUT, timeout=600).returncode
                except subprocess.TimeoutExpired:
                    out.write(b"\nThe last look ran out of time after 600 seconds.\n")
                    code = 124
                except OSError:
                    out.write(b"The last look could not start.\n")
                    code = 126
        except OSError:
            raise Held("cannot write last_look.txt in the job's work folder")
        if code:
            raise Held(f"the last look stopped the page (exit {code}); what it found is in last_look.txt of the job's work folder")

    # ------------------------------------------------------------ commit, push, publish

    def unpack(self, commit, folder, *paths):
        """The commit's own files, out of the repository."""
        archive = folder + ".tar"
        self.git(self.clone, "archive", "--format=tar", "-o", archive, commit, *paths, what=f"cannot read {commit[:8]} of the page repo")
        shutil.rmtree(folder, ignore_errors=True)
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")
        os.remove(archive)

    def commit(self, bench, page, listed, words):
        """The listed files over `page`'s own -> the new commit, or None when the page repo has them already."""
        index, build = os.path.join(self.work, "index"), os.path.join(self.work, "build")
        what = "cannot make the page commit"
        self.git(self.clone, "read-tree", page, index=index, what=what)
        self.git(build, f"--git-dir={os.path.join(self.clone, '.git')}", "--work-tree=.", "add", "-f", "--",
                 *(f"dist/{n}" for n in sorted(listed)), index=index, what=what)
        if dp.git(self.clone, "diff", "--cached", "--quiet", page, index=index)[0] == 0:
            return None
        old = dp.git(self.clone, "show", f"{page}:dist/cells.csv")
        with open(os.path.join(build, "dist", "cells.csv")) as fh:
            new_cells = fh.read()
        before, after = dp.csv_rows(old[1] if old[0] == 0 else ""), dp.csv_rows(new_cells)
        numbers = dp.number_changes(old[1], new_cells) if old[0] == 0 else None
        msg = (f"dist: the page from the bench at {bench[:8]} — {words}; `cells.csv` {len(after - before)} rows added, "
               f"{len(before - after)} removed ({len(after)} rows)" + (f"; {numbers}" if numbers else "")
               + f"; checks: {', '.join(self.checks)} PASS\n")
        msg_file = os.path.join(self.work, "message.txt")
        with open(msg_file, "w") as fh:
            fh.write(self.clean(msg))
        sha, why = dp.make_index_commit(self.clone, index, page, msg_file)
        if not sha:
            raise Held(f"{what}: {why}")
        self.unpack(sha, os.path.join(self.work, "page"))
        wrong = differ(os.path.join(self.work, "page", "dist"), listed)
        if wrong:
            raise Held(f"the page commit does not hold the compared build: {', '.join(wrong[:4])}")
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
            raise Held(f"not published: a file of the page commit changed on this machine: {', '.join(wrong[:4])}")
        self.row["publish"] = dp.publish(folder, True, self.sw["publish"], clean=self.clean)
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

    def prepare_work(self):
        # Leave the last look's output in place while the same inputs wait for another try.
        shutil.rmtree(self.work, ignore_errors=True)
        os.makedirs(self.work)

    def run(self, again):
        """-> what was done, in a few words."""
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
        if not same:
            good = {}                              # another page was put on main
        if self.host["records"] is None and good.get("records"):
            raise Held("the last page had other records, and page_records names none: set it again, or write false to go on without them")
        left = self.state.get("publish")
        if left and newest != left["commit"]:
            self.save(publish=None)
            left = None
        stale = left and good.get("records") != records
        retry = left and not stale and self.sw["publish"] and (again or time.time() - left.get("failed", 0) >= RETRY_S)
        if retry:
            self.prepare_work()
            if records:
                self.pack_records(records)
            dp.log(f"publishing {newest[:8]}, which was pushed before")
            self.unpack(newest, os.path.join(self.work, "page"))
            self.publish(newest, sums(os.path.join(self.work, "page", "dist")), newest)
            self.ledger(page=f"{newest[:8]}, pushed before")
            self.row = {"started": self.row["started"]}
            bench, page = self.fetch()
            current = self.newest(page)
            if newest != current:
                newest, good = current, {}
        inputs = {"bench": bench, "page": page}
        if records:
            inputs["records"] = records
        local = self.state.get("local")
        if not self.sw["push_page"] and local and local["page"] == page:
            good, stale = local, False
        words = self.news(bench, page, newest, records, good, stale)
        if not words:
            if self.sw["publish"] and self.state.get("publish"):
                return f"nothing new; the publication of {self.state['publish']['commit'][:8]} is tried again later"
            self.save(trouble=None, held=None)
            return "nothing new"
        held, soon = self.state.get("held") or {}, self.too_soon()
        if not again and all(held.get(k) == inputs.get(k) for k in ("bench", "page", "records")) and time.time() - held["at"] < RETRY_S:
            raise Held(held["why"])
        if not again and soon:
            dp.log(f"{words}: the page host is asked for the next build in {math.ceil(soon / 60)} min")
            if held:
                raise Held(held["why"])
            if not self.state["builds"][-1]["failed"] and not self.state.get("publish"):
                self.save(trouble=None)             # the last page is out, the next one only waits for its time
            return "waits for the next build"
        if not retry:
            self.prepare_work()
            if records:
                self.pack_records(records)
        dp.log(f"building: {words} (bench {bench[:8]}, page {page[:8]})")
        self.step("send")
        try:
            listed = self.build(bench, page, records)
            if self.host.get("last_look"):
                self.last_look()
            self.step("commit")
            sha = self.commit(bench, page, listed, words)
            build = {**inputs, "commit": sha}
            if sha:
                self.row["page_commit"] = sha
                if self.sw["push_page"]:
                    self.save(pushing=dict(build, publish=self.sw["publish"]))
                self.step("push")
                self.row["push_page"] = dp.push(self.clone, sha, {sha}, self.sw["push_page"], "page")
                dp.log(self.clean(self.row["push_page"]))
                if self.sw["push_page"] and not self.row["push_page"].startswith("pushed"):
                    raise Held(self.row["push_page"])       # another commit on the page repo: the next start builds on it
        except Held as e:
            if self.built:
                self.save(held={**inputs, "at": time.time(), "why": self.clean(str(e))})
            raise
        if sha and self.sw["push_page"]:
            self.pushed(self.state["pushing"])
        else:
            self.state["builds"][-1]["failed"] = False
            if sha:
                self.save(local=build, held=None)
            else:
                self.save(good=build, local=None, held=None)
        if not sha and stale and self.sw["publish"]:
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
        return note


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--switch", help=f"the switch file (default: <checkout>/{dp.SWITCH_REL})")
    ap.add_argument("--again", action="store_true", help="by hand: do not wait the hour after a build that failed, nor for the gap between two builds")
    ap.add_argument("--checkout", default=ROOT, help="the bench checkout whose keys, switch and logs are used (default: this one)")
    args = ap.parse_args(argv)
    top = os.path.realpath(args.checkout)
    try:
        sw = dp.load_switch(args.switch or os.path.join(top, dp.SWITCH_REL))
    except dp.Usage as e:
        print(f"page_job: {e}", file=sys.stderr)
        return 2
    host, why = dp.page_host(top)
    if not host and not why:
        dp.log(f"page job: no page host in {dp.LOCAL_PATHS_REL}, a post builds the page itself")
        return 0
    if why or not sw["page_repo"]:
        why = why or f"the switch names no page repo ({switches.why_off(args.switch or os.path.join(top, dp.SWITCH_REL), 'page_repo')})"
        dp.log(f"page held: {why}")
        Job(top, host, sw).say(why)
        return 1
    os.makedirs(os.path.dirname(host["clone"]), exist_ok=True)
    lock = open(host["clone"] + ".lock", "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        dp.log("page job: another one runs")
        return 0
    job = Job(top, host, sw)
    if job.state.get("step"):
        job.say(f"the page job before this one was cut off at: {job.state['step']}; it starts again")
    try:
        dp.log("page job: " + job.run(args.again))
        code = 0
    except Committing:
        code = 0
    except Held as e:
        why = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "<address>", job.clean(str(e)).replace(host["name"], "<page host>"))
        dp.log(f"page held: {why}")
        job.say(why)
        code = 1
    except Exception as e:  # noqa: BLE001 — the ledger must say what stopped the job
        dp.log("error:\n" + job.clean(traceback.format_exc()))
        job.say(f"error: {type(e).__name__}: {short(job.clean(str(e)), 200)}")
        code = 1
    job.save(step=None)
    if not code:
        shutil.rmtree(job.work, ignore_errors=True)     # what was held stays for a person until the next run
    return code


if __name__ == "__main__":
    sys.exit(main())
