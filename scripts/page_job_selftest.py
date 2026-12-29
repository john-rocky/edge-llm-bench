#!/usr/bin/env python3
"""Selftest for page_job.py: temp git repos with local bare remotes, a stub ssh whose host is a folder here, a stub of the page
repo's tools/host_build.sh. No device, no network, nothing published. Every world of repos is independent of the others: they
are tested in four processes at a time.

  python3 scripts/page_job_selftest.py     # exit 0 = pass
"""
import contextlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import dashboard_post as dp  # noqa: E402
import page_job as pj  # noqa: E402
from dashboard_post_selftest import (STUB_CHECK, STUB_INDEPENDENT, STUB_PAGE_BUILD, _fails, commit_paths, new_repo, ok,  # noqa: E402
                                     remote_main, sh, write)
from warm_python import beside  # noqa: E402

SUMMARY = "results/summary/device-runs.csv"
# The page host: a folder of this machine (FAKE_HOST, its HOME); FAKE_SSH breaks one thing.
STUB_SSH = '''#!/usr/bin/env python3
import hashlib, os, re, subprocess, sys, time
a = sys.argv[1:]
while a[0].startswith("-"):
    a = a[2:] if a[0] == "-o" else a[1:]
name, command = a
home, case = os.environ["FAKE_HOST"], os.environ.get("FAKE_SSH", "")
kind = "run" if "host_build.sh" in command else "fetch" if command.startswith("tar -czf") else "send"
if "/records.part" in command:
    kind = "records"
# the pieces of a copy, and the command that puts the page together, belong to the copy that stands in the log
part = "cat > " in command or "/tree; }" in command
if not part:
    with open(os.path.join(home, "ssh.log"), "a") as fh:
        fh.write(kind + "\\n")
if case == "gone":
    print("ssh: connect to host 192.0.2.7 port 22: Operation timed out", file=sys.stderr)
    sys.exit(255)
if case == "full" and kind == "send":
    sys.exit("tar: tree/dist/index.html: Cannot write: No space left on device")
if kind == "records" and case == "cut-records":
    there = re.search(r"cat (\\S+)/copy/", command)[1].replace('"$HOME"', home)
    os.truncate(os.path.join(there, "copy", "03"), 1)
    done = subprocess.run(["/bin/sh", "-c", command], env=dict(os.environ, HOME=home), stderr=subprocess.DEVNULL)
    sys.exit("tar: results/raw/one-other-folder: copy cut" if done.returncode else 0)
if kind == "run" and case == "held-rows":
    print("host-build error: held_rows: 2 of the listed records are neither in the bench nor in a second folder. The first is one-other-folder")
    sys.exit(4)
if kind == "run" and case == "quiet":
    with open(os.path.join(home, "command"), "w") as fh:
        fh.write(command)
    print("wait 3 of 3 for 600 s: a marker file keeps the host quiet")
    print("host-build error: the host is not free: a marker file keeps the host quiet: the build does not start")
    sys.exit(74)
if kind == "run" and case.startswith("load "):
    print(f"host-build error: the host is not free: the load is {case[5:]} (it starts below 40): the build does not start")
    sys.exit(74)
if kind == "run" and case == "little disk":
    print("host-build error: 79.5 GiB free on the host's disk, 80 or less: the build does not start")
    sys.exit(73)
if kind == "run" and case == "other build":
    sys.exit(75)
if kind == "fetch" and (case == "cut-back" or case == "cut-once" and not os.path.exists(os.path.join(home, case))):
    open(os.path.join(home, case), "w").close()
    sys.stdout.buffer.write(b"half")
    sys.exit(255)
if kind == "run" and case == "go":
    open(os.path.join(home, "started"), "w").close()
    while not os.path.exists(os.path.join(home, "go")):
        time.sleep(0.05)
if kind == "run" and case == "slow":
    time.sleep(30)
if kind == "fetch" and case in ("differs", "both"):
    built = subprocess.check_output(["/bin/sh", "-c", "echo " + command.split(" -C ")[1].split(" ")[0]],
                                    env=dict(os.environ, HOME=home), text=True).strip()
    with open(os.path.join(built, "dist", "cells.csv"), "a") as fh:
        fh.write("another row\\n")
    if case == "both":
        with open(os.path.join(built, "dist", "cells.csv"), "rb") as fh:
            new = hashlib.sha256(fh.read()).hexdigest()
        with open(os.path.join(built, "dist.sha256")) as fh:
            lines = fh.read().splitlines()
        with open(os.path.join(built, "dist.sha256"), "w") as fh:
            fh.writelines((new + ln[64:] if ln.endswith("  cells.csv") else ln) + "\\n" for ln in lines)
p = subprocess.run(["/bin/sh", "-c", command], env=dict(os.environ, HOME=home), stdout=subprocess.PIPE)
out = p.stdout
if kind == "run" and case == "no-end":
    out = b"".join(out.splitlines(True)[:-1])
if kind == "run" and case == "fewer":
    out = b"".join(ln for ln in out.splitlines(True) if not ln.startswith(b"rc check_aa "))
if kind == "run" and case == "end-one":
    out = out.replace(b" rc=0 page=", b" rc=1 page=")
if kind == "run" and case == "exit-one":
    sys.stdout.buffer.write(out)
    sys.exit(1)
if kind == "run" and case == "other-end":
    out = out.replace(b"host-build end 2", b"host-build end 1")
if kind == "run" and case == "cut":
    sys.stdout.buffer.write(out.splitlines(True)[0])    # the rest is said at the end
    sys.exit(255)
sys.stdout.buffer.write(out)
sys.exit(p.returncode)
'''
# The page repo's tools/host_build.sh by its contract alone: arguments, files, step lines, end mark.
STUB_HOST_BUILD = '''#!/bin/bash
root=$1 run=$2 page=$3 bench=$4; b=$root/builds/$run; t=$b/tree; worst=0
sha() { "$FAKE_PY" -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$1"; }
step() {
  n=$1; shift; "$FAKE_PY" "$@" > "$b/checks/$n.out" 2>&1; rc=$?
  echo "rc $n $rc 0.1"
  [ $rc = 0 ] || { worst=1; { grep -E "^(FAIL|ERROR)" "$b/checks/$n.out"; tail -n 1 "$b/checks/$n.out"; } | sed "s/^/log $n | /"; }
}
echo "host-build start $run waited=7 load=1.0 free=200.0"
mkdir "$b/dist" "$b/checks"
git clone -q "$FAKE_BENCH" "$b/bench" && git -C "$b/bench" checkout -q "$bench" || { echo "host-build error: no bench"; exit 4; }
export EDGE_LLM_BENCH=$b/bench
step build "$t/build.py" --out-dir "$b/dist"
if [ "$PAGE_BUILD_WORDS_RC" = 1 ]; then
  echo "rc new_words 0 0.1"
  [ "$FAKE_SSH" = no-words ] || "$FAKE_PY" "$t/tools/new_words.py" > "$b/checks/new_words.txt"
fi
for c in check_against_bench_dashboard check_regression check_aa render_check; do step $c "$t/tools/$c.py" --dist "$b/dist"; done
[ ! -e "$t/tools/check_independent.py" ] || step check_independent "$t/tools/check_independent.py" --dist "$b/dist"
if [ "$FAKE_PAGE_FAIL" = rule ]; then echo "rc regression_watch 1 0.1"; worst=1; else echo "rc regression_watch 0 0.1"; fi
echo "rc unit_tests 0 0.1 3 of 3 tests"
for f in "$b"/dist/*; do echo "$(sha "$f")  $(basename "$f")"; done > "$b/dist.sha256"
echo "host-build end $run rc=$worst page=$page bench=$bench list=$(sha "$b/dist.sha256")"
exit $worst
'''
STUB_PUBLISH = '''#!/usr/bin/env bash
here="$(cd "$(dirname "$0")/.." && pwd)"
[ "$FAKE_PUBLISH" != fail ] || { echo "no network" >&2; exit 1; }
"$FAKE_PY" -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$here/dist/index.html" >> "$FAKE_PUBLISHED"
'''
# The job in a process of its own that ends itself, as a kill would, at one point: right after the step AT began, or right
# after the call AT of this module or of dashboard_post came back.
KILLED = '''import os, signal, sys
sys.path.insert(0, sys.argv[1])
import dashboard_post as dp, page_job as pj
from page_job_selftest import clock
pj.time = clock(int(os.environ["FAKE_AHEAD"]))
at = sys.argv[2]
def then_kill(real):
    def call(*a, **k):
        got = real(*a, **k)
        os.kill(os.getpid(), signal.SIGKILL)
        return got
    return call
if at.startswith("after "):
    owner = {"push": dp, "publish": dp, "commit": pj.Job, "unpack": pj.Job, "fetch": pj.Job, "bring_back": pj.Job}[at[6:]]
    setattr(owner, at[6:], then_kill(getattr(owner, at[6:])))
else:
    real = pj.Job.save
    def save(self, **kept):
        real(self, **kept)
        if kept.get("step") == at:
            os.kill(os.getpid(), signal.SIGKILL)
    pj.Job.save = save
sys.exit(pj.main(sys.argv[3:]))
'''


def clock(ahead, stands=None):
    """The module `time` for the job, `ahead` seconds later than this computer's clock, or at the second `stands` all the time."""
    def now():
        return time.time() + ahead if stands is None else stands
    return SimpleNamespace(time=now, gmtime=lambda: time.gmtime(now()),
                           strftime=time.strftime, monotonic=time.monotonic, sleep=time.sleep)


class World:
    """A bench with its remote, somebody else's clone of it, a page repo with its remote, a page host."""

    def __init__(self, tmp, name):
        self.dir = d = os.path.join(tmp, name)
        os.makedirs(os.path.join(d, "host"))
        self.bench, self.bench_remote = os.path.join(d, "bench"), os.path.join(d, "bench.git")
        new_repo(self.bench, self.bench_remote)
        write(os.path.join(self.bench, ".gitignore"), "/logs/\n/ops/local-paths.json\n")
        write(os.path.join(self.bench, SUMMARY), "campaign,file\nfirst,a\n")
        commit_paths(self.bench, "initial", ".gitignore", "results")
        self.other = os.path.join(d, "other")
        sh(d, "git", "clone", "-q", "-b", "main", self.bench_remote, self.other)
        for k in ("user.email", "user.name", "commit.gpgsign"):
            sh(self.other, "git", "config", k, sh(self.bench, "git", "config", k))
        self.page, self.page_remote = os.path.join(d, "page"), os.path.join(d, "page.git")
        new_repo(self.page, self.page_remote)
        write(os.path.join(self.page, "build.py"), STUB_PAGE_BUILD)
        for c in dp.PAGE_CHECKS:
            write(os.path.join(self.page, c), STUB_CHECK)
        write(os.path.join(self.page, "tools", "publish_gcs.sh"), STUB_PUBLISH)
        write(os.path.join(self.page, "tools", "host_build.sh"), STUB_HOST_BUILD)
        write(os.path.join(self.page, "tools", "nightly-skip.json"), "{}")
        commit_paths(self.page, "the page's code", "build.py", "tools")
        for n in dp.PAGE_DATA:
            write(os.path.join(self.page, "dist", n), "old\n")
        write(os.path.join(self.page, "dist", "kept.png"), "a file no build writes\n")
        commit_paths(self.page, f"dist: the page from the bench at {self.at()[:8]} — by hand", "dist")
        write(os.path.join(d, "bin", "ssh"), STUB_SSH)
        os.chmod(os.path.join(d, "bin", "ssh"), 0o755)
        self.switch()
        self.clone, self.lock = os.path.join(d, "own", "clone"), os.path.join(d, "timing-lock")
        self.keys = dict(page_host="fakehost", page_host_dir="~/runs/page", page_clone=self.clone, mac_timing_lock=self.lock,
                         page_host_quiet="/dev/shm/quiet", page_host_min_gap_minutes=0, another="x")
        self.set_keys(self.keys)
        self.env = {"PATH": os.path.join(d, "bin") + os.pathsep + os.environ["PATH"], "FAKE_HOST": os.path.join(d, "host"),
                    "FAKE_BENCH": self.bench_remote, "FAKE_PY": sys.executable, "FAKE_PUBLISHED": os.path.join(d, "published.txt"),
                    "FAKE_SSH": "", "FAKE_PAGE_FAIL": "", "FAKE_PUBLISH": "",
                    "COPYFILE_DISABLE": "1"}       # the stand-in host may be a Mac, whose tar adds "._" files; the real one is Linux

    def switch(self, **on):
        write(os.path.join(self.bench, "ops", "autopilot", "switch.json"),
              json.dumps(dict(dict(push_bench=True, push_page=True, publish=True, page_repo=self.page), **on)))

    def set_keys(self, keys):
        write(os.path.join(self.bench, "ops", "local-paths.json"), keys if isinstance(keys, str) else json.dumps(keys))

    def at(self):
        return remote_main(self.bench_remote)

    def sitting(self, name, path=SUMMARY, where=None):
        """Somebody pushes a record (or another file) to the bench's origin/main."""
        where = where or self.other
        sh(where, "git", "pull", "-q", "--ff-only", "origin", "main")
        write(os.path.join(where, path), name + "\n", "a")
        commit_paths(where, name, path)
        return self.at()

    def run(self, *args, **env):
        """One start of the job -> (exit, output, the ssh calls)."""
        self.new_second()
        with patch.dict(os.environ, dict(self.env, **env)), contextlib.redirect_stdout(io.StringIO()) as out, \
                patch.object(pj, "time", clock(self.ahead, self.stands)):
            rc = pj.main(["--checkout", self.bench, *args])
        self.last = int(self.now())
        return rc, out.getvalue(), self.calls()

    ahead, last, stands = 0, 0, None

    def now(self):
        return time.time() + self.ahead if self.stands is None else self.stands

    @contextlib.contextmanager
    def at_second(self, second):
        """The clock of the runs in here stands at this second: what the job counts does not depend on how long this computer takes
        for a run. After it the clock goes on from there."""
        self.stands = second
        try:
            yield
        finally:
            self.stands, self.ahead = None, second - int(time.time())

    def new_second(self):
        """The ssh calls from here on, in a second of their own: a run is named by the second its build begins in, which on a slow
        computer is a later one than its start, and two in one second would have one folder. (In use, starts are ten minutes apart.)
        Nobody waits for that second: the job's clock goes on to it."""
        write(os.path.join(self.env["FAKE_HOST"], "ssh.log"), "")
        last = int(self.now()) if self.last is None else self.last      # a job in a process of its own came before: it has ended by now
        if self.stands is None:
            self.ahead += max(0, last + 1 - int(self.now()))
        assert int(self.now()) > last, "two runs in one second"
        self.last = None

    def spawn(self, at, **env):
        self.new_second()
        return subprocess.Popen([sys.executable, "-c", KILLED, os.path.join(ROOT, "scripts"), at, "--checkout", self.bench],
                                env=dict(os.environ, FAKE_AHEAD=str(self.ahead), **dict(self.env, **env)),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def change_state(self, **changes):
        path = os.path.join(self.bench, dp.LOG_REL, pj.STATE_NAME)
        if os.path.exists(path):
            write(path, json.dumps(dict(self.state(), **changes)))

    def later(self, minutes):
        """The newest build lies that many minutes back from now, the ones before it as far from it as they were."""
        builds = self.state()["builds"]
        back = builds[-1]["at"] - int(self.now()) + minutes * 60
        self.change_state(builds=[dict(b, at=b["at"] - back) for b in builds])

    def person_page(self, bench, text):
        """A person pushes a page made by hand from this bench commit, and publishes it -> its commit."""
        sh(self.page, "git", "pull", "-q", "--ff-only", "origin", "main")
        write(os.path.join(self.page, "dist", "index.html"), text + "\n")
        commit_paths(self.page, f"dist: {text}, from the bench at {bench[:8]}", "dist/index.html")
        write(self.env["FAKE_PUBLISHED"], text.replace(" ", "-") + "\n", "a")
        return remote_main(self.page_remote)

    def calls(self):
        return read(os.path.join(self.env["FAKE_HOST"], "ssh.log")).split()

    def shown(self):
        """The bench commit the page repo's newest commit names, on its origin/main."""
        m = pj.NAMES_BENCH.match(sh(self.page_remote, "git", "log", "-1", "--format=%s", "main"))
        return m and m[1]

    def pages(self):
        return int(sh(self.page_remote, "git", "rev-list", "--count", "main"))

    def published(self):
        path = self.env["FAKE_PUBLISHED"]
        return read(path).split() if os.path.exists(path) else []

    def rows(self):
        path = os.path.join(self.bench, dp.LOG_REL, dp.LEDGER_NAME)
        if not os.path.exists(path):
            return []
        head, *rows = (ln.split("\t") for ln in read(path).splitlines())
        return [dict(zip(head, r)) for r in rows]

    def state(self):
        return json.loads(read(os.path.join(self.bench, dp.LOG_REL, pj.STATE_NAME)))

    def is_out(self, bench):
        """The page of this bench commit is on origin/main, built from it, and is what was published last."""
        index = subprocess.run(["git", "-C", self.page_remote, "show", "main:dist/index.html"], capture_output=True).stdout
        cells = sh(self.page_remote, "git", "show", "main:dist/cells.csv")
        return (self.shown() == bench[:8] and cells == sh(self.bench_remote, "git", "show", f"{bench}:{SUMMARY}")
                and self.published()[-1:] == [pj.hashlib.sha256(index).hexdigest()])


def read(path):
    with open(path) as fh:
        return fh.read()


def until(true, seconds=600):
    end = time.monotonic() + seconds
    while not true() and time.monotonic() < end:
        time.sleep(0.05)
    return true()


def new_record_cases(tmp):
    print("--- a new record: built, compared, committed, pushed, published once")
    w = World(tmp, "good")
    head = sh(w.bench, "git", "rev-parse", "HEAD")
    first = w.sitting("s1")
    rc, out, calls = w.run()
    row = w.rows()[-1]
    ok(rc == 0 and calls == ["send", "run", "fetch"] and w.is_out(first) and w.pages() == 3 and len(w.published()) == 1,
       f"the page of the new bench commit is out (exit {rc}, {calls}, names {w.shown()})")
    subject = sh(w.page_remote, "git", "log", "-1", "--format=%s", "main")
    ok("1 bench commit since" in subject and "2 rows added, 0 removed" in subject and "regression_watch, unit_tests PASS" in subject,
       f"its message ({subject})")
    ok(len(w.rows()) == 1 and row["dirs"] == "page job" and row["page_commit"] == remote_main(w.page_remote) and not row["bench_commit"]
       and row["page"].startswith("page host: build 0 0.1s; check_against_bench_dashboard 0") and "(3 of 3 tests)" in row["page"]
       and row["push_page"].startswith("pushed page") and row["publish"].startswith("published") and "s of work here" in row["note"]
       and "(7 s of it in line)" in row["note"], f"one ledger line ({row['page'][:60]}…; {row['note']})")
    ok("fakehost" not in read(os.path.join(w.bench, dp.LOG_REL, dp.LEDGER_NAME)) + out, "the host's name is in neither the ledger nor the output")
    ok(sh(w.page_remote, "git", "show", "main:dist/kept.png") == "a file no build writes"
       and "screenshot-overview.png" in sh(w.page_remote, "git", "ls-tree", "--name-only", "main:dist"),
       "every listed file is committed, a new one too; a file no build writes stays")
    ok(sh(w.bench, "git", "rev-parse", "HEAD") == head and not sh(w.bench, "git", "status", "--porcelain", "-uno")
       and sh(w.bench, "git", "rev-parse", "refs/remotes/origin/main") == head and os.listdir(w.clone) == [".git"],
       "the bench checkout and its origin/main are as before; the clone has no working tree")

    print("--- the same commits again; changes the page does not read; a change of the page's code")
    rc, out, calls = w.run()
    ok(rc == 0 and not calls and "nothing new" in out and len(w.rows()) == 1, "the same commits: no second build, no ledger line")
    w.sitting("a doc", "docs/a.md")
    rc, out, calls = w.run()
    ok(rc == 0 and not calls and w.pages() == 3, "a bench commit the page does not read: no build")
    write(os.path.join(w.page, "build.py"), STUB_PAGE_BUILD.replace('n + "\\n"', 'n + " new\\n"'))
    sh(w.page, "git", "pull", "-q", "--ff-only", "origin", "main")
    commit_paths(w.page, "Page: new code", "build.py")
    rc, out, calls = w.run()
    ok(rc == 0 and calls == ["send", "run", "fetch"] and w.is_out(w.at()) and "the page's code at" in out
       and sh(w.page_remote, "git", "show", "main:dist/index.html").startswith("index.html new"),
       "new code on the page repo with no new record: built and out")
    ok(w.run()[2] == [], "and not again")
    for name, path in (("a test", "scripts/test_of_a_rule.py"), ("a deeper one", "scripts/why/rule_selftest.py"), ("its data", "scripts/testdata/rule/a.json")):
        w.sitting(name, path)
    rc, out, calls = w.run()
    ok(rc == 0 and not calls, "tests of the bench and their data: no build")
    for name, path in (("a rule", "scripts/a_rule_of_tomorrow.py"), ("a rule's table", "methodology/a_table_of_tomorrow.tsv")):
        w.sitting(name, path)
        rc, out, calls = w.run()
        ok(rc == 0 and calls == ["send", "run", "fetch"] and "1 bench commit since" in out,
           f"{name} alone, with no new record, in a file that nothing here names ({path}): built")
        ok(w.run()[2] == [], "and not again")
    write(os.path.join(w.page, "README.md"), "words\n")
    sh(w.page, "git", "pull", "-q", "--ff-only", "origin", "main")
    commit_paths(w.page, "README", "README.md")
    pages, lines = w.pages(), len(w.rows())
    rc, out, calls = w.run()
    ok(rc == 0 and calls and w.pages() == pages and len(w.rows()) == lines and "unchanged" not in out and w.run()[2] == [],
       "a build equal to the page: nothing committed, no ledger line, not built again")

    print("--- two sittings and a commit by somebody else while the host builds")
    a = w.sitting("s2")
    p = w.spawn("never", FAKE_SSH="go")
    ok(until(lambda: os.path.exists(os.path.join(w.env["FAKE_HOST"], "started"))), "the host builds")
    rc, out, calls = w.run()
    ok(rc == 0 and "another one runs" in out, "a second start ends at once")
    w.sitting("s3")
    w.sitting("a model", "models/m.json")
    b = w.sitting("s4")
    write(os.path.join(w.env["FAKE_HOST"], "go"), "")
    ok(p.wait() == 0 and w.is_out(a), "the page of the commit it was built for goes out")
    pages = w.pages()
    rc, out, calls = w.run()
    ok(rc == 0 and calls == ["send", "run", "fetch"] and w.is_out(b) and w.pages() == pages + 1 and "3 bench commits since" in out,
       "the next start builds once for all three")
    os.remove(os.path.join(w.env["FAKE_HOST"], "go"))
    os.remove(os.path.join(w.env["FAKE_HOST"], "started"))

    print("--- the page repo moves while the host builds")
    c = w.sitting("s5")
    p = w.spawn("never", FAKE_SSH="go")
    until(lambda: os.path.exists(os.path.join(w.env["FAKE_HOST"], "started")))
    sh(w.page, "git", "pull", "-q", "--ff-only", "origin", "main")
    write(os.path.join(w.page, "README.md"), "more words\n")
    commit_paths(w.page, "a person's commit", "README.md")
    published = w.published()
    write(os.path.join(w.env["FAKE_HOST"], "go"), "")
    ok(p.wait() == 1 and w.shown() is None and w.published() == published and "is not an ancestor" in w.rows()[-1]["note"],
       "the build of the older page commit is neither pushed nor published")
    rc, out, calls = w.run()
    ok(rc == 0 and w.is_out(c) and sh(w.page_remote, "git", "show", "main:README.md") == "more words", "the next start builds on the new one")
    os.remove(os.path.join(w.env["FAKE_HOST"], "go"))


def last_look_cases(tmp):
    print("--- the last look at the new words")
    w = World(tmp, "look")
    program = os.path.join(w.dir, "read-words")
    output = w.clone + ".work/last_look.txt"
    write(program, """#!/bin/sh
[ "$#" = 1 ] && [ "$1" = "$FAKE_WORDS" ] && [ "$(cat "$1")" = "new words" ] || exit 2
if read line; then exit 3; fi
echo ran >> "$0.calls"
echo first-line
echo second-line >&2
exit "${FAKE_LOOK:-0}"
""")
    w.env["FAKE_WORDS"] = w.clone + ".work/build/checks/new_words.txt"
    w.sitting("one")
    for value in (program, program + "-missing", w.dir, None, False, "", "relative"):
        w.set_keys(dict(w.keys, page_last_look=value))
        rc, out, calls = w.run()
        ok(rc == 1 and not calls and "page_last_look in ops/local-paths.json cannot be used" in out,
           "an unusable program holds the page before the build")
    os.chmod(program, 0o755)
    w.set_keys(dict(w.keys, page_last_look="~/read-words"))
    with patch.dict(os.environ, HOME=w.dir):
        ok(dp.page_host(w.bench)[0]["last_look"] == program, "a program in the home folder")
    w.set_keys(dict(w.keys, page_last_look=program))
    rc, out, calls = w.run()
    ok(rc == 1 and "without checks/new_words.txt" in out and not w.published(), "an older build without the file is held")

    write(os.path.join(w.page, "tools/new_words.py"), 'print("new words")\n')
    commit_paths(w.page, "list the new words", "tools/new_words.py")
    pages, rows = w.pages(), len(w.rows())
    rc, out, calls = w.run(FAKE_LOOK="1")
    ok(rc == 1 and w.pages() == pages and not w.published() and "the last look stopped the page (exit 1)" in out
       and w.state()["builds"][-1]["failed"] and len(w.rows()) == rows + 1 and "last_look.txt" in w.rows()[-1]["note"],
       "exit 1 holds the page before commit and counts as a failed build")
    rc, again, calls = w.run(FAKE_LOOK="1")
    ok(rc == 1 and not calls and "is used again" in again and len(w.rows()) == rows + 1 and read(program + ".calls") == "ran\n" * 2,
       "the same inputs are looked at again without a second build or ledger line")
    kept = out + again + read(os.path.join(w.bench, dp.LOG_REL, dp.LEDGER_NAME)) + json.dumps(w.state())
    ok(read(output) == "first-line\nsecond-line\n" and "first-line" not in kept and "second-line" not in kept,
       "both streams stay only in the work folder")

    index = os.path.join(w.clone + ".work", "build", "dist", "index.html")
    whole = read(index)
    write(index, whole + "changed here")
    rc, out, calls = w.run()
    ok(rc == 1 and not calls and "is used again" not in out and read(program + ".calls") == "ran\n" * 2 and w.pages() == pages,
       "a kept build with a changed file is not used, and the hour holds")
    write(index, whole)
    words = w.env["FAKE_WORDS"]
    write(words, "other words\n")
    rc, out, calls = w.run()
    ok(rc == 1 and not calls and "is used again" not in out and read(program + ".calls") == "ran\n" * 2, "nor one with other words")
    rc, out, calls = w.run("--again", FAKE_SSH="no-words")
    ok(rc == 1 and "without checks/new_words.txt" in out and read(program + ".calls") == "ran\n" * 2, "the file must come back")
    rc, out, calls = w.run("--again", FAKE_SSH="differs")
    ok(rc == 1 and "sha256 list" in out and read(program + ".calls") == "ran\n" * 2, "the comparison comes first")
    with patch.object(pj.Job, "step", autospec=True, side_effect=pj.Job.step) as step:
        rc, out, calls = w.run("--again")
    steps = [c.args[1] for c in step.call_args_list]
    ok(rc == 0 and w.is_out(w.at()) and steps[steps.index("commit") - 1] == "last look" and "new_words 0" in w.rows()[-1]["page"],
       "exit 0 lets the page go out after the last look")

    last = w.sitting("two")
    rc, out, calls = w.run(FAKE_PUBLISH="fail")
    good = rc == 1 and w.state().get("publish")
    rc, out, calls = w.run("--again", FAKE_LOOK="1")
    ok(good and rc == 0 and not calls and w.is_out(last) and len(read(program + ".calls").splitlines()) == 4,
       "publication after the push is tried again without a second look")

    last = w.sitting("words")
    rc, out, calls = w.run(FAKE_LOOK="1")
    builds = w.state()["builds"]
    rc, out, calls = w.run()
    ok(rc == 0 and not calls and w.is_out(last) and len(w.state()["builds"]) == len(builds) and not w.state()["builds"][-1]["failed"]
       and not w.state()["held"] and not w.state()["trouble"],
       "a held page goes out at the next start once the last look passes, with the build it was held with")
    last = w.sitting("refused")
    hook = os.path.join(w.page_remote, "hooks", "pre-receive")
    write(hook, "#!/bin/sh\nexit 1\n")
    os.chmod(hook, 0o755)
    rc, out, calls = w.run()
    refused = rc == 1 and calls and "push" in out and not w.is_out(last)
    os.remove(hook)
    rc, out, calls = w.run()
    ok(refused and rc == 0 and not calls and w.is_out(last), "after a push that was refused the same build is pushed at the next start")

    w.sitting("three")
    write(program, '#!/bin/sh\nsleep 2 &\necho $! > "$0.pid"\nwait\n')
    with patch.object(pj, "LOOK_LIMIT_S", 0.3, create=True):
        rc, out, calls = w.run()
    child = int(read(program + ".pid"))

    def gone():
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return True
        status = f"/proc/{child}/stat"
        try:
            return read(status).split()[2] == "Z"
        except FileNotFoundError:
            return False
        except ProcessLookupError:      # it ended between the open and the read
            return True

    try:
        ok(rc == 1 and "exit 124" in out and "ran out of time" in read(output) and until(gone, 1),
           "the time limit holds the page and stops the checker child")
    finally:
        if not gone():
            os.kill(child, signal.SIGKILL)
    write(program, "#!/no/such/program\n")
    rc, out, calls = w.run("--again")
    ok(rc == 1 and "exit 126" in out and "could not start" in read(output), "a program that cannot start holds the page")
    for script, reason in (('rm "$1"', "changed or removed checks/new_words.txt"),
                           ('head -c 50000000 /dev/zero', "wrote more than 1 MiB")):
        write(program, "#!/bin/sh\n" + script + "\nexit 0\n")
        before, published = remote_main(w.page_remote), w.published()
        rc, out, calls = w.run("--again")
        ok(rc == 1 and reason in out and before == remote_main(w.page_remote) and published == w.published(),
           f"the checker holds the page when it {reason}")
    for command, reason in (('touch "$b/checks/other"; ln -s other "$b/checks/new_words.txt"', "as a regular file"),
                            ('printf "\\377" > "$b/checks/new_words.txt"', "is not UTF-8")):
        sh(w.page, "git", "pull", "-q", "--ff-only", "origin", "main")
        write(os.path.join(w.page, "tools/host_build.sh"), STUB_HOST_BUILD.replace(
            '  echo "rc new_words 0 0.1"', '  ' + command + '\n  echo "rc new_words 0 0.1"'))
        commit_paths(w.page, "return unusual words", "tools/host_build.sh")
        before = remote_main(w.page_remote)
        write(program, "#!/bin/sh\nexit 0\n")
        rc, out, calls = w.run("--again", FAKE_SSH="no-words")
        ok(rc == 1 and reason in out and before == remote_main(w.page_remote), f"unreadable words hold the page ({reason})")
    w.set_keys(w.keys)
    rc, out, calls = w.run("--again", FAKE_SSH="no-words")
    ok(rc == 0 and w.is_out(w.at()), "without the key the job needs no file or program")


def look_world(tmp, name):
    w = World(tmp, name)
    write(os.path.join(w.page, "tools/new_words.py"), 'print("new words")\n')
    commit_paths(w.page, "list the new words", "tools/new_words.py")
    w.sitting(name)
    w.program = os.path.join(w.dir, "look")
    write(w.program, '#!/bin/sh\nexit "${FAKE_LOOK:-0}"\n')
    os.chmod(w.program, 0o755)
    w.keys.update(page_last_look=w.program)
    w.set_keys(w.keys)
    return w


def reuse_cases(tmp):
    w = World(tmp, "repeat-refusal")
    w.sitting("refused")
    hook = os.path.join(w.page_remote, "hooks", "pre-receive")
    write(hook, "#!/bin/sh\nexit 1\n")
    os.chmod(hook, 0o755)
    for second in ("1000000000", "1000000001"):
        w.run(GIT_COMMITTER_DATE=second + " +0000")
    ok(len(w.rows()) == 1 and "rejected" in w.state()["trouble"]["why"] and not w.calls(),
       "the same push refusal with a different commit id gets one ledger line")

    w = look_world(tmp, "reuse")
    work = w.clone + ".work"
    w.run(FAKE_LOOK="1")
    rows = len(w.rows())
    w.run(FAKE_LOOK="124")
    ok(len(w.rows()) == rows + 1 and "exit 124" in w.rows()[-1]["note"] and "exit 124" in w.state()["trouble"]["why"],
       "a changed last look exit is visible in both places")
    step = pj.Job.step
    words = os.path.join(work, "build", "checks", "new_words.txt")

    def change(self, name):
        step(self, name)
        if name == "last look":
            write(words, "another build\n")

    with patch.object(pj.Job, "step", change):
        rc, out, calls = w.run("--again")
    ok(rc == 1 and not calls and not w.published() and "changed before" in out,
       "different words after the timing wait cannot stand in for the compared ones")
    write(words, "new words\n")
    transcript = os.path.join(work, "last_look.txt")
    if os.path.exists(transcript):
        os.unlink(transcript)
    os.mkdir(transcript)
    write(os.path.join(work, "index.lock"), "")
    write(os.path.join(work, "index"), "cut")
    w.set_keys(dict(w.keys, page_host_min_gap_minutes=170))
    builds = w.state()["builds"]
    rc, out, calls = w.run()
    ok(rc == 0 and not calls and w.is_out(w.at()) and w.state()["builds"] == [dict(builds[0], failed=False)],
       "a leftover index and lock do not block retries or move the build time")
    w.sitting("more")
    ok("waits for the next build" in w.run()[1], "the recovered build now enforces the gap")
    w.set_keys(w.keys)
    w.run(FAKE_LOOK="1")
    os.symlink("gone", os.path.join(work, "build", "dist", "broken"))
    rc, out, calls = w.run("--again")
    ok(rc == 0 and calls and w.is_out(w.at()), "an unreadable kept build can be replaced")

    w.sitting("two builds")
    w.run(FAKE_LOOK="1")
    write(os.path.join(work, "build", "dist", "index.html"), "changed")
    w.ahead += 2 * pj.RETRY_S
    killed = w.spawn("after bring_back", FAKE_PAGE_FAIL="rule").wait()
    pages = w.pages()
    rc, out, calls = w.run(FAKE_PAGE_FAIL="rule")
    ok(killed == -signal.SIGKILL and rc == 1 and calls and pages == w.pages() and "regression_watch" in out
       and all(b["failed"] for b in w.state()["builds"][-3:]),
       "a killed replacement with identical bytes and a failed check cannot inherit an earlier pass")
    old = w.state()["held"]
    old.pop("whole", None)
    w.change_state(held=old)
    ok(w.run()[0] == 1 and not w.calls() and w.run("--again")[2] and w.is_out(w.at()),
       "a hold from before whole builds waits, then rebuilds")


def retry_cases(tmp):
    w = look_world(tmp, "pending-and-held")
    w.run(FAKE_PUBLISH="fail")
    w.sitting("newer")
    w.run(FAKE_LOOK="1")
    rc, out, calls = w.run("--again")
    ok(rc == 0 and not calls and w.is_out(w.at()) and len(w.state()["builds"]) == 2,
       "retrying an older publication leaves the newer compared build available")
    w.sitting("program")
    w.run(FAKE_PUBLISH="fail")
    published = w.published()
    write(w.program, "#!/bin/sh\nexit 1\n")
    rc, out, calls = w.run("--again")
    ok(rc == 1 and calls and "last look stopped" in out and w.published() == published,
       "a replacement program must approve a pending publication")
    write(w.program, "#!/bin/sh\nexit 0\n")
    ok(w.run("--again")[0] == 0 and w.is_out(w.at()), "the new program approves the kept build")

    w = look_world(tmp, "local-retry")
    w.run(FAKE_LOOK="1")
    w.switch(push_page=False)
    pages = w.pages()
    failed = w.run(FAKE_PUBLISH="fail")[0]
    w.run()
    visible = w.state()["trouble"]
    rc, out, calls = w.run("--again")
    ok(failed == 1 and visible and rc == 0 and not calls and len(w.published()) == 1 and w.pages() == pages
       and not w.state()["trouble"], "a failed upload with push off stays visible and retries the local commit")

    w = look_world(tmp, "skip")
    repo = os.path.join(w.dir, "records")
    new_repo(repo, repo + ".git")
    write(os.path.join(repo, "results/raw/one/row"), "one")
    commit_paths(repo, "record", "results")
    w.set_keys(dict(w.keys, page_records=repo))
    w.run(FAKE_LOOK="1")
    lock = os.path.join(repo, ".git", "index.lock")
    write(lock, "")
    quiet = w.run()
    os.remove(lock)
    rc, out, calls = w.run()
    ok(quiet == (0, "", []) and rc == 0 and not calls and w.is_out(w.at()),
       "a quiet start while a record is committed preserves the held build")


def reuse_settings_cases(tmp):
    w = look_world(tmp, "reuse-settings")
    w.run(FAKE_LOOK="1")
    other = w.program + "-new"
    write(other, "#!/bin/sh\nexit 2\n")
    os.chmod(other, 0o755)
    w.set_keys(dict(w.keys, page_last_look=other))
    rc, out, calls = w.run("--again")
    ok(rc == 1 and not calls and "exit 2" in out and not w.published(), "the replacement checker sees the kept words")
    w.set_keys({k: v for k, v in w.keys.items() if k != "page_last_look"})
    w.switch(publish=False)
    rc, out, calls = w.run("--again")
    ok(rc == 0 and calls and w.shown() == w.at()[:8] and not w.published(),
       "removing the last look rebuilds and the publication switch applies")

    w.switch()
    w.set_keys(w.keys)
    w.sitting("move")
    w.run(FAKE_LOOK="1")
    main = w.person_page(w.at(), "another page")
    rc, out, calls = w.run("--again")
    ok(rc == 0 and not calls and remote_main(w.page_remote) == main and len(w.published()) == 1,
       "a page put on main between starts supersedes the kept build")

    w.sitting("records")
    w.run(FAKE_LOOK="1")
    for folder in ("first", "second"):
        repo = os.path.join(w.dir, folder)
        new_repo(repo, repo + ".git")
        write(os.path.join(repo, "results/raw/one/row"), folder)
        commit_paths(repo, folder, "results")
        w.set_keys(dict(w.keys, page_records=repo))
        rc, out, calls = w.run(FAKE_LOOK="1")
        ok(rc == 1 and "records" in calls and w.state()["held"]["records"] == dp.rev(repo, "HEAD"),
           f"the {folder} records commit needs its own build")
    w.set_keys(dict(w.keys, page_records=False))
    rc, out, calls = w.run()
    ok(rc == 0 and calls == ["send", "run", "fetch"] and w.is_out(w.at()),
       "turning records off does not reuse a held build with other records")


def group_cases(tmp):
    w = look_world(tmp, "group")
    with patch.object(os, "killpg", side_effect=PermissionError):
        rc, out, calls = w.run()
        ok(rc == 0 and w.is_out(w.at()), "EPERM for an ended checker group is harmless")
        w.sitting("child")
        write(w.program, '#!/bin/sh\n(sleep 1; echo survived > "$0.late") >/dev/null 2>&1 &\nexit 0\n')
        rc, out, calls = w.run()
        ok(rc == 0 and not until(lambda: os.path.exists(w.program + ".late"), 1.3),
           "even after the checker exits, a live child is stopped on a group signal error")
        write(w.program, '#!/bin/sh\nsleep 1\necho survived > "$0.late"\n')
        w.sitting("timeout")
        with patch.object(pj, "LOOK_LIMIT_S", 0.1):
            rc, out, calls = w.run()
        ok(rc == 1 and "exit 124" in out and not os.path.exists(w.program + ".late"),
           "a group signal error cannot make the job wait for a live checker to finish")


def lock_failure_cases(tmp):
    w = World(tmp, "lock-failure")
    w.sitting("lock")
    w.run()
    lock = w.clone + ".lock"
    os.unlink(lock)
    os.mkdir(lock)
    rc, out, calls = w.run()
    why = "cannot use the page job lock"
    ok(rc == 1 and not calls and why in out and why in w.state()["trouble"]["why"] and why in w.rows()[-1]["note"],
       "a lock that cannot be opened is reported in the log, state and ledger")
    os.rmdir(lock)
    ok(w.run()[0] == 0 and not w.state()["trouble"], "fixing the lock path lets the job recover")


def pending_look_cases(tmp):
    w = World(tmp, "pending-look")
    write(os.path.join(w.page, "tools/new_words.py"), 'print("new words")\n')
    commit_paths(w.page, "list the new words", "tools/new_words.py")
    bench = w.sitting("pending")
    rc, out, calls = w.run(FAKE_PUBLISH="fail")
    ok(rc == 1 and w.state().get("publish") and not w.published(), "the page was pushed and publication failed")
    program = os.path.join(w.dir, "look")
    write(program, "#!/bin/sh\nexit 1\n")
    os.chmod(program, 0o755)
    w.set_keys(dict(w.keys, page_last_look=program))
    rc, out, calls = w.run("--again")
    ok(rc == 1 and "the last look stopped the page" in out and not w.published(),
       "a pending page cannot bypass a newly configured last look")
    write(program, "#!/bin/sh\nexit 0\n")
    rc, out, calls = w.run("--again")
    ok(rc == 0 and w.is_out(bench), "the pending page goes out once the new check passes")


def records_cases(tmp):
    print("--- records of another repository")
    w = World(tmp, "records")
    repo = os.path.join(w.dir, "another-checkout")
    builds = os.path.join(w.env["FAKE_HOST"], "runs", "page", "builds")

    def there():
        return os.path.join(builds, max(os.listdir(builds)), "records")

    def change(path, text):
        write(os.path.join(repo, path), text)
        sh(repo, "git", "add", "--", path)
        sh(repo, "git", "commit", "-qm", "change")
        return dp.rev(repo, "HEAD")

    w.sitting("one")
    rc, out, calls = w.run()
    ok(rc == 0 and dp.page_host(w.bench)[0].get("records", "") is None and calls == ["send", "run", "fetch"]
       and not os.path.exists(there()) and "records" not in w.state()["good"], "without page_records only the page goes there")
    new_repo(repo, repo + ".git")
    w.set_keys({"page_records": repo})
    ok("page_host in" in (dp.page_host(w.bench)[1] or ""), "page_records alone requires the page host")
    for kind, folder in (("missing", repo + "-gone"), ("no checkout", os.path.join(w.bench, "results")), ("no commit", repo)):
        w.set_keys(dict(w.keys, page_records=folder))
        rc, out, calls = w.run()
        ok(rc == 1 and not calls and "set page_records to a git checkout" in w.rows()[-1]["note"] and folder not in out + str(w.rows()),
           f"page_records: {kind}, held without naming the folder")

    path = "results/raw/one-other-folder/README.md"
    change("README.md", "words")
    change("FOLDERS.txt", "more words")
    change("scripts/data/list.local.json", "[]")
    first = change(path, "committed")
    write(os.path.join(repo, path), "another tool writes here")
    write(os.path.join(repo, "untracked"), "new")
    send = ["send", "records", "run", "fetch"]
    rc, out, calls = w.run()
    ok(rc == 0 and calls == send and w.state()["good"].get("records") == first and "building: new records of this computer" in out
       and not w.run()[2], "a good build from before page_records: built once, the commit remembered even for an unchanged page")
    ok(pj.sums(there()) == {n: pj.hashlib.sha256(b).hexdigest() for n, b in ((path, b"committed"), ("scripts/data/list.local.json", b"[]"))}
       and not os.path.exists(there() + ".part") and read(os.path.join(repo, path)) == "another tool writes here",
       "the whole commit arrives, except the two top files; the checkout stays as it was")
    for n in ("README.md", "FOLDERS.txt"):
        change(n, "other words")
        rc, out, calls = w.run()
        ok(rc == 0 and not calls and w.state()["good"].get("records") == first, f"{n} alone does not start a build")
    second = change(path, "second")
    rc, out, calls = w.run(FAKE_PAGE_FAIL="rule")
    again, _, tried = w.run()
    ok(rc == again == 1 and calls == send and not tried and (w.state().get("held") or {}).get("records") == second,
       "new records alone start a build; after a failure the same commit waits")
    change(path, "third")
    before = w.state()["builds"]
    rc, out, calls = w.run(FAKE_SSH="cut-records")
    ok(rc == 1 and calls == send[:2] and not os.path.exists(there()) and w.state()["builds"] == before
       and "records" in w.rows()[-1]["note"] and "one-other-folder" not in out + str(w.rows()),
       "a new records commit ends the wait; a cut copy leaves no records folder, counts no build and names no file")
    rc, out, calls = w.run(FAKE_SSH="held-rows")
    ok(rc == 1 and calls == send[:3] and "The first" not in out
       and all(name not in out + str(w.rows()) + str(w.state()) for name in (repo, "one-other-folder"))
       and w.rows()[-1]["note"].endswith("held_rows: 2 of the listed records are neither in the bench nor in a second folder"),
       "retried at once; the host line and the ledger do not name the folder")

    w.sitting("two")
    change(path, "fourth")
    real_ssh, real_news, waited = pj.Job.ssh, pj.Job.news, []

    def next_commit(self, *args):
        change(path, "fifth")
        return real_news(self, *args)

    def meanwhile(self, command, limit, **kw):
        result = real_ssh(self, command, limit, **kw)
        if w.calls() == ["send"] and "tar -xzf" in command:        # the page is there, the records are not
            write(w.lock, "timing")
            pj.time.sleep = release
        return result

    def release(seconds):
        waited.append(w.calls())
        os.remove(w.lock)

    with patch.object(pj.Job, "ssh", meanwhile), patch.object(pj.Job, "news", next_commit):
        rc, out, calls = w.run()
    subject = sh(w.page_remote, "git", "log", "-1", "--format=%s", "main")
    ok(rc == 0 and waited == [["send"]] and calls == send and read(os.path.join(there(), path)) == "fourth"
       and " and new records of this computer" in subject
       and all(name not in out + subject + str(w.rows()) + str(w.state()) for name in (repo, "one-other-folder"))
       and not os.path.exists(os.path.join(w.bench, path))
       and path not in sh(w.page_remote, "git", "ls-tree", "-r", "--name-only", "main"),
       "a timing run delays the copy, the chosen commit still goes; both reasons in the message, records in neither repo")
    sh(repo, "git", "rm", "-q", path, "scripts/data/list.local.json")
    sh(repo, "git", "commit", "-qm", "only the two top files left")
    rc, out, calls = w.run()
    ok(rc == 1 and not calls and "0 files below results/raw/" in out, "the last record gone: held before sending")

    change(path, "sixth")
    for marker, what in (("rebase-merge", "rebase"), ("rebase-apply/applying", "am"), ("MERGE_HEAD", "merge"),
                         ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"), ("BISECT_LOG", "bisect")):
        file = os.path.join(repo, ".git", marker)
        write(file, "unfinished")
        rc, out, calls = w.run()
        ok(rc == 1 and not calls and what in w.rows()[-1]["note"], f"unfinished {what} holds the page")
        os.remove(file)
        if "/" in marker:
            os.rmdir(os.path.dirname(file))
    lock = os.path.join(repo, ".git", "index.lock")
    lines = len(w.rows())
    write(lock, "")
    rc, out, calls = w.run()
    ok(rc == 0 and not calls and not out and len(w.rows()) == lines, "a commit in progress: a quiet start")
    os.utime(lock, (1, 1))
    rc, out, calls = w.run()
    ok(rc == 1 and not calls and "index.lock" in w.rows()[-1]["note"], "a lock older than an hour holds the page")
    os.remove(lock)

    os.symlink("target", os.path.join(repo, "README.md.link"))
    sh(repo, "git", "add", "README.md.link")
    sh(repo, "git", "update-index", "--add", "--cacheinfo", "160000", first, "nested/module")
    with open(os.path.join(repo, "FOLDERS.txt"), "wb") as fh:
        fh.truncate(51 * 1024 * 1024)
    sh(repo, "git", "add", "FOLDERS.txt")
    sh(repo, "git", "commit", "-qm", "bad tree")
    rc, out, calls = w.run()
    ok(rc == 1 and not calls and all(n in out for n in ("1 symbolic link", "1 submodule", "1 file"))
       and "nested" not in out and "FOLDERS.txt" not in out, "links, submodules and large files counted even outside raw")
    sh(repo, "git", "rm", "-q", "--cached", "nested/module", "README.md.link", "FOLDERS.txt")
    change(".gitattributes", path + " export-ignore\n")
    rc, out, calls = w.run()
    ok(rc == 1 and not calls and "1 missing" in out and "one-other-folder" not in out, "export-ignore: held before sending")


def other_page_cases(tmp):
    print("--- which records reached the page")
    name = "folder.[other]"
    path = f"results/raw/{name}/a/row"
    build = STUB_PAGE_BUILD + f"""
row = os.path.join(a.out_dir, '..', 'records', {path!r})
if os.path.isfile(row):
    with open(os.path.join(a.out_dir, 'index.html'), 'a') as f:
        f.write('overlay=' + open(row).read())
    with open(os.path.join(a.out_dir, 'overlay.txt'), 'w') as f:
        f.write(open(row).read())
"""
    with patch.dict(globals(), STUB_PAGE_BUILD=build):
        w = World(tmp, "overlay")
    repo = os.path.join(w.dir, "other-checkout")
    new_repo(repo, repo + ".git")
    keys = dict(w.keys, page_records=repo)

    def save(row):
        write(os.path.join(repo, path), row)
        sh(repo, "git", "add", path)
        sh(repo, "git", "commit", "-qm", "row")

    def shown():
        return sh(w.page_remote, "git", "show", "main:dist/index.html").partition("overlay=")[2]

    save("one")
    w.sitting("plain")
    w.run(FAKE_PUBLISH="fail")
    w.set_keys(dict(w.keys, page_records=repo + "-missing"))
    rc, out, calls = w.run("--again")
    ok(rc == 1 and not calls and not w.published(), "a missing checkout holds even the retry of a page without other records")
    w.set_keys(keys)
    with patch.object(dp, "number_changes", return_value=f"{repo} {name} is a row"):
        rc, out, calls = w.run("--again")
    msg = sh(w.page_remote, "git", "log", "-1", "--format=%B", "main")
    ok(rc == 0 and calls and shown() == "one" and len(w.published()) == 1 and w.is_out(w.at()),
       "only the rebuilt page goes out")
    ok("is a row" not in msg and all(n not in out + msg + str(w.state()) + str(w.rows()) for n in (repo, name)),
       "builds with other records keep arbitrary cell status text out of all four places")

    sh(w.page, "git", "pull", "-q", "--ff-only", "origin", "main")
    write(os.path.join(w.page, dp.PAGE_INDEPENDENT), STUB_INDEPENDENT.replace("results/raw/a", repo + "/" + name))
    commit_paths(w.page, "check", dp.PAGE_INDEPENDENT)
    rc, out, calls = w.run(FAKE_PAGE_FAIL="check_independent")
    kept = [out, w.rows()[-1]["note"], (w.state().get("trouble") or {}).get("why", ""), (w.state().get("held") or {}).get("why", "")]
    ok(rc == 1 and all("failed on the page host: check_independent" in text and repo not in text and name not in text
                       for text in kept), "a check's full path stays out of the log, the ledger and both state reasons")
    secret = "sample-value-from-a-record"
    real_ssh = pj.Job.ssh

    def diagnostic(self, command, limit, **kw):
        rc, stdout, stderr = real_ssh(self, command, limit, **kw)
        if "host_build.sh" in command:
            stdout = "log build | " + secret + "\n" + stdout.replace("3 of 3 tests", secret)
        return rc, stdout, stderr

    save("diagnostics")
    with patch.object(pj.Job, "ssh", diagnostic), patch.object(dp, "number_changes", return_value=secret):
        rc, out, calls = w.run("--again")
    msg = sh(w.page_remote, "git", "log", "-1", "--format=%B", "main")
    ok(rc == 0 and all(secret not in text for text in (out, str(w.rows()), str(w.state()), msg)),
       "unstructured host output and cell status text stay out of diagnostics and the commit")
    save("hook")
    hook = os.path.join(w.clone, ".git", "hooks", "pre-commit")
    write(hook, f"#!/bin/sh\necho {secret}\nexit 1\n")
    os.chmod(hook, 0o755)
    rc, out, calls = w.run("--again")
    os.remove(hook)
    ok(rc == 1 and "cannot make the page commit" in out and all(secret not in text for text in (out, str(w.rows()), str(w.state()))),
       "refusing Git hooks cannot copy their output to diagnostics")
    published_after_diagnostics = len(w.published()) - 1
    save("two")
    w.run(FAKE_PUBLISH="fail")
    save("three")
    rc, out, calls = w.run("--again")
    ok(rc == 0 and calls and shown() == "three" and len(w.published()) == published_after_diagnostics + 2 and w.is_out(w.at()),
       "a pending page with other records is replaced before publication")
    w.switch(push_page=False, publish=False)
    save("four")
    rc, out, calls = w.run()
    ok(rc == 0 and calls and shown() == "three" and not w.run()[2], "push off: a records-only change is built once")
    w.switch()
    ok(w.run()[0] == 0 and shown() == "four" and w.is_out(w.at()), "push on: that page goes out")
    save("five")
    killed = w.spawn("after push").wait()
    rc, out, calls = w.run()
    ok(killed == -signal.SIGKILL and rc == 0 and not calls and shown() == "five" and w.is_out(w.at()) and not w.run()[2],
       "killed after push: the same page is published without a build")

    for key in ({}, {"page_records": None}, {"page_records": ""}):
        w.set_keys(dict(w.keys, **key))
        rc, out, calls = w.run()
        ok(rc == 1 and not calls and "the last page had other records, and page_records names none: set it again, or write false to go on without them" in out,
           f"no silent removal with {key}")
    for value in (0, 1, True, []):
        w.set_keys(dict(w.keys, page_records=value))
        rc, out, calls = w.run()
        ok(rc == 1 and not calls and "page_records in" in out, f"invalid page_records held: {value}")
    w.set_keys(keys)
    save("six")
    w.run(FAKE_PAGE_FAIL="rule")
    w.set_keys(dict(w.keys, page_records=False))
    rc, out, calls = w.run()
    files = sh(w.page_remote, "git", "ls-tree", "-r", "--name-only", "main")
    ok(rc == 0 and calls == ["send", "run", "fetch"] and not shown() and w.is_out(w.at()) and not w.run()[2],
       "false ends the wait before a retry and rebuilds once without records")
    ok("dist/overlay.txt" not in files and "dist/kept.png" in files,
       "the rebuild without records retires previously generated files and preserves the page repository's static files")
    for value in (None, ""):
        w.set_keys(dict(w.keys, page_records=value))
        w.sitting("more")
        rc, out, calls = w.run()
        ok(rc == 0 and calls == ["send", "run", "fetch"], f"a page without other records stays that way with {value!r}")


def other_local_cases(tmp):
    w = World(tmp, "other-local")
    repo = os.path.join(w.dir, "other-input")
    new_repo(repo, repo + ".git")
    record = "results/raw/fixture/row"
    write(os.path.join(repo, record), "fixture\n")
    commit_paths(repo, "add fixture input", record)
    w.sitting("local")
    w.switch(push_page=False, publish=True)
    w.set_keys(dict(w.keys, page_records=repo))
    rc, out, calls = w.run()
    ok(rc == 0 and len(w.published()) == 1, "a page with other records can be uploaded with push off")
    w.set_keys(w.keys)
    rc, out, calls = w.run()
    ok(rc == 1 and not calls and "the last page had other records" in out,
       "removing the setting holds even after a publication with push off")
    w.set_keys(dict(w.keys, page_records=False))
    rc, out, calls = w.run()
    ok(rc == 0 and calls == ["send", "run", "fetch"] and len(w.published()) == 2,
       "explicit false replaces the page with other records")


def held_cases(tmp):
    print("--- anything short of a whole, compared build holds the page: said once, tried again when it can help")
    pj.BACK_WAIT_S = 0
    w = World(tmp, "held")
    for i, (case, env, why, calls_want, again) in enumerate((
            ("the host is gone", dict(FAKE_SSH="gone"), "connect to host <address> port 22", ["send"], ["send"]),
            ("its disk is full", dict(FAKE_SSH="full"), "No space left on device", ["send"], ["send"]),
            ("it is kept quiet", dict(FAKE_SSH="quiet"), "waits for the host: the host is not free: a marker file", ["send", "run"], ["send", "run"]),
            ("its load is high", dict(FAKE_SSH="load 50.0"), "waits for the host: the host is not free: the load is 50.0", ["send", "run"], ["send", "run"]),
            ("it has too little disk", dict(FAKE_SSH="little disk"), "waits for the host: 79.5 GiB free", ["send", "run"], ["send", "run"]),
            ("another build runs there", dict(FAKE_SSH="other build"), "waits for the host: another build", ["send", "run"], ["send", "run"]),
            ("ssh is cut during the build", dict(FAKE_SSH="cut"), "exit 255, ssh to the page host failed or was cut", ["send", "run"], ["send", "run"]),
            ("ssh is cut on the way back", dict(FAKE_SSH="cut-back"), "did not come back from the page host in 3 tries (exit 255",
             ["send", "run", "fetch", "fetch", "fetch"], []),
            ("no end mark", dict(FAKE_SSH="no-end"), "no end mark from the page host: exit 0", ["send", "run"], []),
            ("the end mark of another run", dict(FAKE_SSH="other-end"), "no end mark from the page host: exit 0", ["send", "run"], []),
            ("every step 0, the end mark not", dict(FAKE_SSH="end-one"), "ended with exit 0, rc=1", ["send", "run", "fetch"], []),
            ("every step 0, the exit not", dict(FAKE_SSH="exit-one"), "ended with exit 1, rc=0", ["send", "run", "fetch"], []),
            ("a returned file differs", dict(FAKE_SSH="differs"), "sha256 list: cells.csv", ["send", "run", "fetch"], []),
            ("a returned file and its line in the list differ", dict(FAKE_SSH="both"), "not the one the end mark names",
             ["send", "run", "fetch"], []),
            ("the page names this home folder", dict(FAKE_PAGE_SUMMARY=os.path.expanduser("~")), "home folder", ["send", "run", "fetch"], []),
            ("a check did not run", dict(FAKE_SSH="fewer"), "not the page repo's: check_aa", ["send", "run", "fetch"], []),
            ("a check fails", dict(FAKE_PAGE_FAIL="check_aa"), "failed on the page host: check_aa", ["send", "run", "fetch"], []),
            ("the regression rules differ", dict(FAKE_PAGE_FAIL="rule"), "failed on the page host: regression_watch", ["send", "run", "fetch"], []))):
        w.sitting(f"h{i}")
        w.change_state(trouble=None)        # the case before may have ended in the same words
        before, pages, lines = remote_main(w.page_remote), w.pages(), len(w.rows())
        rc, out, calls = w.run(**env)
        note = w.rows()[-1]["note"]
        ok(rc == 1 and calls == calls_want and remote_main(w.page_remote) == before and w.published() == [] and why in note
           and len(w.rows()) == lines + 1, f"{case}: held, the ledger says why ({note[:150]})")
        rc, out, calls = w.run(**env)
        ok(rc == 1 and calls == again and len(w.rows()) == lines + 1,
           f"{case}, the next start: {'tried again' if calls else 'not built again within the hour'}, no second ledger line")
    ok(read(os.path.join(w.env["FAKE_HOST"], "command")).startswith("PAGE_BUILD_LIMIT=10800 JOBS=4 PAGE_BUILD_QUIET=/dev/shm/quiet bash "),
       "the host is told which file keeps it quiet, and without the keys three hours a build and four steps at a time")
    w.set_keys(dict(w.keys, page_host_limit_minutes=30, page_host_jobs=12))
    with patch.object(pj.Job, "ssh", autospec=True, side_effect=pj.Job.ssh) as ssh:
        w.run("--again", FAKE_SSH="quiet")
    ok(read(os.path.join(w.env["FAKE_HOST"], "command")).startswith("PAGE_BUILD_LIMIT=1800 JOBS=12 ")
       and [c.args[2] - pj.HOST_WAITS_S for c in ssh.call_args_list if "host_build.sh" in c.args[1]] == [1800],
       "page_host_limit_minutes: the host has 30 minutes for the build, and ssh waits that much longer; page_host_jobs: twelve steps at a time")
    w.set_keys(w.keys)
    rc, out, calls = w.run(FAKE_PAGE_FAIL="rule")
    with patch.object(pj, "RETRY_S", 0):
        rc, out, calls = w.run(FAKE_PAGE_FAIL="rule")
    ok(calls, "an hour later a failed build is tried again")
    last = w.sitting("h-last")
    lines = len(w.rows())
    state = w.state()
    ok("failed on the page host: regression_watch" in state["trouble"]["why"] and 0 <= w.now() - state["trouble"]["since"] < 600
       and w.now() - state["at"] < 600, f"for a watcher: what holds the page and since when ({state['trouble']})")
    w.change_state(trouble=dict(state["trouble"], since=1000))
    w.run(FAKE_PAGE_FAIL="check_aa")
    ok(w.state()["trouble"] == {"why": "failed on the page host: check_aa", "since": 1000}, "another reason: since when stays")
    lines = len(w.rows())
    last = w.sitting("h-last-2")
    rc, out, calls = w.run()
    ok(rc == 0 and w.is_out(last) and len(w.rows()) == lines + 1 and w.state()["trouble"] is None,
       "a new commit is built at once, and the page goes out: nothing holds it any more")
    ok(w.run()[0] == 0, "nothing is held any more")
    w.set_keys(dict(w.keys, page_host_limit_minutes=1))
    with patch.object(pj, "HOST_WAITS_S", -59):
        w.sitting("slow")
        rc, out, calls = w.run(FAKE_SSH="slow")
    ok(rc == 1 and "no answer in 1 s" in w.rows()[-1]["note"], "no answer in time: held")
    w.set_keys(w.keys)
    last = w.sitting("cut-once")
    with patch.object(pj.Job, "ssh", autospec=True, side_effect=pj.Job.ssh) as ssh:
        rc, out, calls = w.run(FAKE_SSH="cut-once")
    ok(rc == 0 and calls == ["send", "run", "fetch", "fetch"] and w.is_out(last)
       and {c.args[2] for c in ssh.call_args_list if "tar -czf - -C" in c.args[1]} == {pj.BACK_LIMIT_S},
       "ssh is cut once on the way back: the same build is fetched again and goes out")
    with tempfile.NamedTemporaryFile() as big:
        big.truncate(6_000_000)
        ok(pj.copy_limit(big.name) == 120 + 200, "a file of 6 MB has 320 s to reach the host")
    with patch.object(pj, "COPY_LIMIT_S", 0), patch.object(pj, "SLOW_LINE", 1):         # all the time comes from the size
        w.sitting("slow-line")
        pieces = []
        with patch.object(pj.Job, "ssh", lambda job, command, limit, ssh=pj.Job.ssh, **kw: (
                pieces.append(len(kw["input"])) if "input" in kw else None, ssh(job, command, max(limit, 60), **kw))[1]):
            w.run()
    ok("did not reach the page host" not in w.rows()[-1]["note"] and len(pieces) == pj.COPY_LINES and max(pieces) - min(pieces) < pj.COPY_LINES ** 2,
       f"the page goes there in {len(pieces)} pieces, with the time of its size ({w.rows()[-1]['note']}, {pieces})")

    last = w.sitting("no-list")
    sh(w.page, "git", "pull", "-q", "--ff-only", "origin", "main")
    sh(w.page, "git", "rm", "-q", "tools/nightly-skip.json")
    sh(w.page, "git", "commit", "-q", "-m", "no skip list")
    sh(w.page, "git", "push", "-q", "origin", "main")
    rc, out, calls = w.run()
    ok(rc == 1 and not calls and "the page repo has no tools/nightly-skip.json" in w.rows()[-1]["note"], "a page repo without its skip list: held, nothing sent")
    sh(w.page, "git", "revert", "--no-edit", "HEAD")
    sh(w.page, "git", "push", "-q", "origin", "main")
    ok(w.run()[0] == 0 and w.is_out(last), "with it: out")

    print("--- the host is away for two hours: twelve starts, sittings meanwhile")
    lines = len(w.rows())
    for i in range(12):
        if i % 5 == 0:
            last = w.sitting(f"away{i}")
        rc, out, calls = w.run(FAKE_SSH="gone")
    ok(rc == 1 and len(w.rows()) == lines + 1, "one ledger line for the two hours")
    rc, out, calls = w.run()
    ok(rc == 0 and calls == ["send", "run", "fetch"] and w.is_out(last) and len(w.rows()) == lines + 2, "the host is back: one build for all of it")


def independent_cases(tmp):
    print("--- the second, independent count of the page")
    w = World(tmp, "independent")
    new = w.sitting("i1")
    rc, out, calls = w.run()
    ok(rc == 0 and w.is_out(new) and w.rows()[-1]["page"].endswith("; skipped check_independent (the page repo does not have it yet)")
       and "page check check_independent not run: the page repo does not have it yet" in out, "the page repo has none yet: said, and the page goes out")
    sh(w.page, "git", "pull", "-q", "--ff-only", "origin", "main")
    write(os.path.join(w.page, "tools", "check_independent.py"), STUB_INDEPENDENT)
    commit_paths(w.page, "a second count of the page", "tools/check_independent.py")
    new = w.sitting("i2")
    rc, out, calls = w.run()
    ok(rc == 0 and w.is_out(new) and "check_independent 0 " in w.rows()[-1]["page"] and "skipped" not in w.rows()[-1]["page"]
       and "check_independent" in sh(w.page_remote, "git", "log", "-1", "--format=%s", "main"), "it finds nothing wrong: the page goes out, and its commit names the check")
    w.sitting("i3")
    before, published = remote_main(w.page_remote), w.published()
    rc, out, calls = w.run(FAKE_PAGE_FAIL="check_independent")
    note = w.rows()[-1]["note"]
    ok(rc == 1 and remote_main(w.page_remote) == before and w.published() == published
       and note.startswith("page held: failed on the page host: check_independent (FAIL cells: Pixel 8a, ") and "rec.jsonl:4)" in note
       and "Galaxy" not in note and w.state()["trouble"]["why"] in note, f"it finds two wrong values: the old page stays, the note names the first ({note})")
    sh(w.page, "git", "pull", "-q", "--ff-only", "origin", "main")
    write(os.path.join(w.page, "tools", "nightly-skip.json"), json.dumps({"check_independent.py": "too slow"}))
    commit_paths(w.page, "a skip list that names it", "tools/nightly-skip.json")
    before = remote_main(w.page_remote)
    rc, out, calls = w.run()
    ok(rc == 1 and not calls and remote_main(w.page_remote) == before and w.published() == published
       and "names a required check: check_independent.py" in w.rows()[-1]["note"], "no skip list leaves it out")


def gap_cases(tmp):
    print("--- the gap between two builds: no day has more than 8")
    w = World(tmp, "gap")
    w.set_keys({k: v for k, v in w.keys.items() if k != "page_host_min_gap_minutes"})
    first, start = w.sitting("g1"), int(w.now())
    with w.at_second(start):
        ok(w.run()[0] == 0 and w.is_out(first), "the first build does not wait")
    w.sitting("g2")
    lines, said = len(w.rows()), {}
    for s in (6, 7):
        with w.at_second(start + s):
            rc, out, calls = w.run()
        said[s] = (rc, calls, re.findall(r"asked for the next build in (\d+) min", out))
    ok(said == {6: (0, [], ["171"]), 7: (0, [], ["170"])} and len(w.rows()) == lines,
       f"without the key the next one waits until 170 minutes after the start there (the stub's is 7 s after ours), no ledger line ({said})")
    both, free = w.sitting("g3"), start + 7 + 170 * 60
    w.change_state(trouble={"why": "cannot fetch", "since": 1000})
    with w.at_second(free - 1):
        calls = w.run()[2]
    ok(calls == [] and w.state()["trouble"] is None, f"a second before that: not yet, and nothing holds the page ({calls})")
    with w.at_second(free):
        rc, out, calls = w.run()
    ok(rc == 0 and calls == ["send", "run", "fetch"] and w.is_out(both) and "2 bench commits since" in out, "then one build for both sittings")
    new = w.sitting("g4")
    ok(w.run()[2] == [] and w.run("--again")[0] == 0 and w.is_out(new), "--again does not wait")
    w.sitting("g5")
    w.later(171)
    calls = [w.run(FAKE_SSH=f"load {load}")[2] for load in (41.5, 43.0)]
    ok(calls == [["send", "run"]] * 2, f"a host that was not free is asked again at the next start ({calls})")
    ok(w.run(FAKE_PAGE_FAIL="check_aa")[2] == ["send", "run", "fetch"], "then a build that fails")
    w.sitting("g6")
    ok(w.run(FAKE_PAGE_FAIL="check_aa")[2] == ["send", "run", "fetch"], "the first one after it does not wait; it fails too")
    new, lines = w.sitting("g7"), len(w.rows())
    rc, out, calls = w.run()
    ok(rc == 1 and not calls and len(w.rows()) == lines and "check_aa" in w.state()["trouble"]["why"], "the next one waits, and the page is still held")
    w.later(171)
    ok(w.run()[0] == 0 and w.is_out(new), "after the gap the page goes out")
    new = w.sitting("g8")
    w.later(171)
    p = w.spawn("commit")
    ok(p.wait() == -signal.SIGKILL and w.run()[0] == 0 and w.is_out(new), "a job killed after its build: the next start does not wait")
    new, now = w.sitting("g9"), int(w.now())
    w.change_state(builds=[{"at": now - 23 * 3600 + i * 60, "failed": False} for i in range(7)] + [{"at": now - 60, "failed": True}])
    ok(w.run()[2] == [], "8 builds in the last 24 hours: not even the first one after a failed one")
    w.later(62)
    ok(w.run()[0] == 0 and w.is_out(new), "the oldest of them is a day back: it goes")


def killed_cases(tmp):
    print("--- a job killed at every step, then the next one")
    w = World(tmp, "killed")
    for i, at in enumerate(("fetch", "after fetch", "send", "build on the page host", "copy back", "commit", "after commit", "push", "after push",
                            "publish", "after publish", "after unpack")):
        new = w.sitting(f"k{i}")
        pages = w.pages()
        p = w.spawn(at)
        killed = p.wait() == -signal.SIGKILL
        for lock in ("index.lock", "refs/remotes/origin/main.lock"):    # of a git killed with it
            if os.path.isdir(w.clone):
                write(os.path.join(w.clone, ".git", lock), "")
        cut, lines = w.pages(), len(w.rows())
        rc, out, calls = w.run()
        built = at not in ("after push", "publish", "after publish")
        ok(killed and rc == 0 and w.is_out(new) and w.pages() == pages + 1 and cut == pages + (not built) and bool(calls) == built
           and w.run()[2] == [], f"killed at '{at}': the next start {'builds' if built else 'only publishes'}, one page commit, out")
        ok(any(r["note"].startswith("page held: the page job before this one was cut off at: ") for r in w.rows()[lines:]),
           f"killed at '{at}': the ledger says so ({w.rows()[lines]['note'][:110]})")

    print("--- a timing run on this computer")
    new = w.sitting("t1")
    write(w.lock, f"a sitting timing pid {os.getpid()} since now\n")
    p = w.spawn("never")
    ok(until(lambda: w.state().get("step") == "fetch (waiting)") and p.poll() is None, "a window is open: the job waits before its first step")
    time.sleep(0.3)
    ok(w.calls() == [], "and touches nothing meanwhile")
    os.remove(w.lock)
    ok(p.wait() == 0 and w.is_out(new), "the window closes: the page goes out")
    new = w.sitting("t2")
    pages = w.pages()
    p = w.spawn("never", FAKE_SSH="go")
    until(lambda: os.path.exists(os.path.join(w.env["FAKE_HOST"], "started")))
    write(w.lock, f"a sitting timing pid {os.getpid()} since now\n")
    write(os.path.join(w.env["FAKE_HOST"], "go"), "")
    ok(until(lambda: w.state().get("step") == "copy back (waiting)") and p.poll() is None and "fetch" not in w.calls() and w.pages() == pages,
       "a window opens while the host builds: nothing comes back, nothing is committed")
    write(w.lock, "")
    ok(p.wait() == 0 and w.is_out(new), "then the rest goes on")
    with subprocess.Popen(["true"]) as gone:
        gone.wait()
    write(w.lock, f"a sitting timing pid {gone.pid} since long ago\n")
    ok(not pj.timing_run(w.lock) and not pj.timing_run(None) and not pj.timing_run(w.lock + ".not"),
       "a line of a process that is gone, no key, no file: no timing run")
    write(w.lock, "a sitting without a pid\n")
    ok(pj.timing_run(w.lock), "a line that names no process counts")
    write(w.lock + ".accuracy", "a sitting without a pid\n")
    ok(not pj.timing_run(w.lock), "a run that only checks answers holds nothing up: its line stands in a second file too")
    os.remove(w.lock + ".accuracy")
    os.remove(w.lock)


def switch_cases(tmp):
    print("--- the switches")
    w = World(tmp, "switches")
    new = w.sitting("w1")
    before = remote_main(w.page_remote)
    w.switch(push_page=False, publish=False)
    rc, out, calls = w.run()
    row = w.rows()[-1]
    ok(rc == 0 and remote_main(w.page_remote) == before and w.published() == [] and row["push_page"].startswith("would push page")
       and row["publish"].startswith("would publish") and w.run()[2] == [], f"off: built once, nothing leaves ({row['push_page']}; {row['publish'][:40]})")
    w.switch()
    rc, out, calls = w.run()
    ok(rc == 0 and w.is_out(new), "on again: the page goes out")
    new = w.sitting("w2")
    rc, out, calls = w.run(FAKE_PUBLISH="fail")
    ok(rc == 1 and w.shown() == new[:8] and "publish failed (exit 1)" in w.rows()[-1]["note"], "a publication that fails is said")
    lines = len(w.rows())
    ok(w.run()[2] == [] and len(w.published()) == 1 and "publish failed" in w.state()["trouble"]["why"], "not tried again within the hour, still said to a watcher")
    w.run("--again", FAKE_PUBLISH="fail")
    ok(len(w.rows()) == lines, "nor said again when it fails the same way")
    new = w.sitting("w3")
    rc, out, calls = w.run(FAKE_PUBLISH="fail")
    ok(rc == 1 and w.shown() == new[:8] and len(w.rows()) == lines + 1 and w.rows()[-1]["page_commit"] == remote_main(w.page_remote),
       "but the next page that is pushed has its line, whatever the publication does")
    rc, out, calls = w.run("--again")
    ok(rc == 0 and calls == [] and w.is_out(new), "then published without a build")


def own_switch_cases(tmp):
    print("--- the switch as committed, and the checkout's own file on top of it (scripts/switches.py)")
    w = World(tmp, "own-switch")
    new = w.sitting("o1")
    before, committed = remote_main(w.page_remote), os.path.join(w.bench, "ops", "autopilot", "switch.json")
    write(committed, read(os.path.join(ROOT, "ops", "autopilot", "switch.json")))
    rc, out, calls = w.run()
    ok(rc == 1 and calls == [] and remote_main(w.page_remote) == before and w.published() == []
       and "the switch names no page repo (this checkout has no switch.local.json)" in w.rows()[-1]["note"],
       f"as committed: nothing is built or leaves, and the ledger says why (exit {rc}, {w.rows()[-1]['note']})")
    write(committed.replace("switch.json", "switch.local.json"), json.dumps(dict(push_page=True, publish=True, page_repo=w.page)))
    rc, out, calls = w.run()
    ok(rc == 0 and w.is_out(new), f"with the checkout's own file the page goes out (exit {rc})")

    print("--- a person pushes and publishes a newer page while the publication waits for a timing run")
    real_step, real_fetch = pj.Job.step, pj.Job.fetch_page

    def meanwhile(self, name):
        real_step(self, name)
        if name == "publish":
            w.person_page(w.at(), f"a person's page {len(w.rows())}")
    new = w.sitting("p1")
    published, lines = w.published(), len(w.rows())
    with patch.object(pj.Job, "step", meanwhile):
        rc, out, calls = w.run()
    row = w.rows()[-1]
    ok(rc == 0 and calls and len(w.published()) == len(published) + 1 and w.published()[-1].startswith("a-person's-page") and len(w.rows()) == lines + 1
       and row["push_page"].startswith("pushed page") and row["publish"] == f"not published: {remote_main(w.page_remote)[:8]} is a newer page on origin/main",
       f"the job's own page is pushed and not published after the newer one, one ledger line ({row['publish']})")
    ok(w.run()[1:] and w.run()[2] == [] and len(w.published()) == len(published) + 1 and len(w.rows()) == lines + 1, "nor at the next starts")
    w.sitting("p2")
    ok(w.run(FAKE_PUBLISH="fail")[0] == 1, "a publication fails")
    published, lines = w.published(), len(w.rows())
    with patch.object(pj.Job, "step", meanwhile):
        rc, out, calls = w.run("--again")
    ok(rc == 0 and not calls and len(w.published()) == len(published) + 1 and w.published()[-1].startswith("a-person's-page") and len(w.rows()) == lines + 1
       and "is a newer page on origin/main" in w.rows()[-1]["publish"], "its second try meets a newer page: not published, one ledger line")
    ok(w.run("--again")[2] == [] and len(w.published()) == len(published) + 1, "nor at the next start")
    new, away = w.sitting("p3"), w.page_remote + ".away"

    def cut(self, name):
        real_step(self, name)
        if name == "publish":
            os.rename(w.page_remote, away)
    published = w.published()
    with patch.object(pj.Job, "step", cut):
        rc, out, calls = w.run()
    os.rename(away, w.page_remote)
    ok(rc == 1 and calls and w.published() == published and "cannot fetch the page repo's origin/main" in w.rows()[-1]["note"],
       "the page repo cannot be asked right before the upload: not published")
    rc, out, calls = w.run()
    ok(rc == 0 and not calls and len(w.published()) == len(published) + 1 and w.is_out(new), "the next start publishes it, without a build")
    w.sitting("p4")
    w.switch(push_page=False)
    published = w.published()
    ok(w.run()[0] == 0 and len(w.published()) == len(published) + 1, "push_page off, publish on: published from the commit that stays here")
    w.switch()
    ok(w.run()[0] == 0 and w.is_out(w.at()), "both on again: out")

    print("--- a sitting and its page are pushed while the job fetches")
    late = []

    def fetch_page(self):
        if not late:
            late.append(w.person_page(w.sitting("f1"), "a page of the newest sitting"))
        return real_fetch(self)
    with patch.object(pj.Job, "fetch_page", fetch_page):
        rc, out, calls = w.run()
    ok(rc == 0 and not calls and remote_main(w.page_remote) == late[0], "the page is not built again from an older bench commit")

    print("--- the bytes that were compared are the bytes that go out")
    real_commit, real_push = pj.Job.commit, dp.push
    w.sitting("b1")
    before, published = remote_main(w.page_remote), w.published()

    def changed_before(self, *a):
        write(os.path.join(self.work, "build", "dist", "cells.csv"), "a changed row\n", "a")
        return real_commit(self, *a)
    with patch.object(pj.Job, "commit", changed_before):
        rc, out, calls = w.run()
    ok(rc == 1 and remote_main(w.page_remote) == before and "does not hold the compared build: cells.csv" in w.rows()[-1]["note"],
       "a file changed after the comparison: not pushed")

    def changed_after(repo, *a, **k):
        write(os.path.join(repo + ".work", "page", "dist", "cells.csv"), "a changed row\n", "a")
        return real_push(repo, *a, **k)
    ok(w.run()[2] == [], "and not built again within the hour")
    with patch.object(dp, "push", changed_after):
        rc, out, calls = w.run("--again")
    ok(rc == 1 and w.published() == published and "changed on this machine: cells.csv" in w.rows()[-1]["note"],
       "a file changed after the commit: not published")
    rc, out, calls = w.run()
    ok(rc == 0 and calls == [] and w.is_out(w.at()), "the next start publishes the commit's own files")

    print("--- a page from a commit that was never pushed; somebody else's folder; the keys")
    sh(w.page, "git", "pull", "-q", "--ff-only", "origin", "main")
    write(os.path.join(w.bench, SUMMARY), "a local record\n", "a")
    sh(w.bench, "git", "commit", "-q", "-am", "a sitting that is not pushed")
    write(os.path.join(w.page, "dist", "cells.csv"), "by hand\n")
    commit_paths(w.page, f"dist: the page, read by a person, from the bench at {sh(w.bench, 'git', 'rev-parse', 'HEAD')[:8]}", "dist/cells.csv")
    new = w.sitting("o1")
    rc, out, calls = w.run()
    subject = sh(w.page_remote, "git", "log", "-1", "--format=%s", "main")
    ok(rc == 0 and w.is_out(new) and "which is not on the bench's origin/main" in subject and "which is not on the bench's origin/main" in w.rows()[-1]["note"],
       f"the published page is of a bench commit that is not on origin/main: the newest one there is built, and it says so ({subject[:170]})")
    w.set_keys(dict(w.keys, page_clone=w.page))
    write(os.path.join(w.page, "mine.txt"), "a person's file\n")
    rc, out, calls = w.run()
    ok(rc == 1 and "not the clone this job made" in w.rows()[-1]["note"] and read(os.path.join(w.page, "mine.txt")),
       "page_clone names a person's checkout: refused, untouched")
    jobs_said = "page_host_jobs in ops/local-paths.json is not a number from 1 to 12"
    for text, why in (("[1", "is unreadable"), ("[]", "is not an object"), (dict(page_host="fakehost"), "page_host_dir in ops/local-paths.json is missing"),
                      (dict(w.keys, page_host_jobs="many"), jobs_said), (dict(w.keys, page_host="-oProxyCommand=x"), "page_host in ops/local-paths.json cannot be used"),
                      (dict(w.keys, page_host_jobs="12"), jobs_said),       # a reason is said once, so no two cases of one reason stand side by side
                      (dict(w.keys, page_host_dir="~/x; ls"), "page_host_dir in"), (dict(w.keys, page_clone="~/../x"), "page_clone in"),
                      (dict(w.keys, page_host_quiet="/x y"), "page_host_quiet in"), (dict(w.keys, page_host_min_gap_minutes="170"), "is not a number of minutes"),
                      (dict(w.keys, page_host_min_gap_minutes=-1), "is not a number of minutes"), (dict(w.keys, page_host_jobs=13), jobs_said), (dict(w.keys, page_host_min_gap_minutes=True), "is not a number of minutes"),
                      (dict(w.keys, page_host_limit_minutes=0), "page_host_limit_minutes in ops/local-paths.json is not a number of minutes"),
                      (dict(w.keys, page_records=w.keys["page_clone"] + ".work"), "page_records in ops/local-paths.json lies in the job's own folder"),
                      (dict(w.keys, page_host_jobs=0), jobs_said)):
        w.set_keys(text)
        rc, out, calls = w.run()
        rows = len(w.rows())
        ok(rc == 1 and not calls and why in w.rows()[-1]["note"] and w.run()[0] == 1 and len(w.rows()) == rows, f"keys that cannot be used: held, said once ({why})")
    w.set_keys({"another": "x"})
    rows = len(w.rows())
    rc, out, calls = w.run()
    ok(rc == 0 and not calls and len(w.rows()) == rows and "a post builds the page itself" in out, "without the keys the job does nothing")


# four processes; what is in one of them runs one after the other
SIDES = ((new_record_cases, switch_cases, independent_cases, retry_cases, group_cases),
         (held_cases, records_cases, reuse_cases),
         (gap_cases, own_switch_cases, other_page_cases, other_local_cases, reuse_settings_cases),
         (killed_cases, last_look_cases, pending_look_cases, lock_failure_cases))


def main():
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="page-job-selftest-"))
    pj.POLL_S = 0.05
    ok(all(os.path.exists(os.path.join(ROOT, p)) for p in pj.READS), "every path the page reads is in this repository")
    try:
        ends = [beside(lambda tmp, side=side: [cases(tmp) for cases in side], tmp, _fails, side[0].__name__) for side in SIDES]
        for end in ends:
            end()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{len(_fails)} FAILED" if _fails else "\nselftest OK")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(main())
