#!/usr/bin/env python3
"""Exercise the earlier page job with local Git remotes and a stub page host.

Run with python3 scripts/page_night_selftest.py.
"""

import contextlib
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from functools import cache
from unittest.mock import patch

sys.dont_write_bytecode = True

import dashboard_post as dp
import page_job
import page_night
from page_job_selftest import SUMMARY, World, commit_paths, sh, write

HEAD = "campaign,source,source_record,timestamp,launch_pass,decode_tps\n"
FILES = (*dp.PAGE_DATA, "latest.json")
HOST = r'''
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

root, run, page, bench = sys.argv[-4:]
work = Path(root, "builds", run)
summary = "results/summary/device-runs.csv"

def git(*args):
    return subprocess.check_output(["git", "-C", os.environ["FAKE_BENCH"], *args], text=True)

def failing(rows, helpers):
    return Path(os.environ["NIGHT_FAIL"]).exists() and (
        "results/raw/queued/" in rows or helpers or
        (os.environ.get("NIGHT_RECORDS_FAIL") and "results/raw/records-queued/" in rows) or
        (os.environ.get("NIGHT_FIRST_FAIL") and
         any(f"results/raw/{name}/" in rows for name in ("settled", "records-settled")))
    )

def search(baseline, archive):
    bench_history = [line.split() for line in git("log", "--first-parent", "--format=%H %ct", bench).splitlines()]
    bench_history = {int(when): sha for sha, when in bench_history[:[sha for sha, _ in bench_history].index(baseline) + 1]}
    states = Path(archive)
    records_history = {int(when): (sha, delta) for sha, when, delta in
               (line.split("\t") for line in (states / "states.tsv").read_text().splitlines())}
    current = (work / "records" / summary).read_text()
    for cutoff in sorted(bench_history.keys() | records_history.keys(), reverse=True):
        if cutoff < max(min(bench_history), min(records_history)):
            break
        b = bench_history[max(t for t in bench_history if t <= cutoff)]
        r, delta = records_history[max(t for t in records_history if t <= cutoff)]
        rows = current
        if delta != "-":
            with tarfile.open(states / delta) as pack:
                if summary in pack.getnames():
                    with pack.extractfile(summary) as file:
                        rows = file.read().decode()
        helpers = "scripts/run_flags.py" in git("ls-tree", "-r", "--name-only", b)
        if not failing(git("show", b + ":" + summary) + rows, helpers):
            prior = git("show", b + ":" + summary) + rows
            latest = git("show", bench + ":" + summary) + current
            earlier_folders = {line.split(",", 1)[0] for line in prior.splitlines()}
            waiting = sorted({line.split(",", 1)[0] for line in latest.splitlines()} - earlier_folders)
            stamp = hashlib.sha256((states / (r[:9] + ".blobs")).read_bytes()).hexdigest()
            print(f"state\t{b}\t{cutoff}\t{r}\t{stamp}")
            for folder in waiting:
                print(f"waits\t{folder}")
            return
    print("NOT FOUND: all fixture pairs failed")
    raise SystemExit(3)

def build():
    bench_rows = git("show", bench + ":" + summary)
    records = work / "records" / summary
    rows = bench_rows + (records.read_text().split("\n", 1)[1] if records.exists() else "")
    marker = os.environ.get("NIGHT_FAIL")
    failed = bool(marker and failing(rows, "scripts/run_flags.py" in git("ls-tree", "-r", "--name-only", bench)))
    manifest = work / "earlier.tsv"
    fault = os.environ.get("NIGHT_BUILD_FAULT")
    notice = os.environ.get("NIGHT_NOTICE", "")
    if manifest.exists():
        state = manifest.read_text().splitlines()[0]
        _, b, cutoff, _, _ = state.split("\t")
        assert b == bench
        day = datetime.datetime.fromtimestamp(int(cutoff), datetime.timezone.utc)
        notice = f"This page holds the measurements that were in the benchmark by {day:%B} {day.day}, {day:%Y, %H:%M} UTC."
        if fault == "failed check":
            failed = True

    dist = work / "dist"
    dist.mkdir()
    (work / "checks").mkdir()
    (work / "checks" / "new_words.txt").write_text("words for the last look\n")
    output = dict.fromkeys(FILES, "{}\n")
    wrong = notice.replace("08:00 UTC.", "08:01 UTC.")
    page_notice = {"missing notice": "", "wrong cutoff": wrong, "duplicate notice": f"{notice} {notice}",
                   "extra cutoff": f"{notice} {wrong}"}.get(fault, notice)
    output.update({"cells.csv": rows, "index.html": f"<p>{page_notice}</p>\n" + rows,
                   "latest.json": json.dumps({"not_yet": notice} if notice else {})})
    if os.environ.get("NIGHT_SEED_FILE"):
        output["seed-only.txt"] = "generated only for the first page\n"
    for name, text in output.items():
        (dist / name).write_text(text)
    sums = "".join(f"{hashlib.sha256((dist / name).read_bytes()).hexdigest()}  {name}\n"
                   for name in sorted(output))
    (work / "dist.sha256").write_text(sums)
    print(f"host-build start {run} waited=0 load=1.0 free=200.0")
    for name in ("build", *CHECKS, "regression_watch", "unit_tests"):
        if fault == "missing check" and name == "check_aa":
            continue
        print(f"rc {name} {int(failed and name == 'check_aa')} 0.1")
        if fault == "duplicate check" and name == "check_aa":
            print(f"rc {name} 0 0.1")
    end_status = int(failed or fault == "bad end status")
    end = f"host-build end {run} rc={end_status} page={page} bench={bench} list={hashlib.sha256(sums.encode()).hexdigest()}"
    if fault == "duplicate end":
        print(end)
    print(end, end="" if fault == "cut end" else "\n")
    raise SystemExit(int(failed))

if sys.argv[1] == "--search":
    search(*sys.argv[2:4])
else:
    build()
'''
SSH = '''#!/bin/sh
while [ "$#" -gt 2 ]; do
    case "$1" in
        -o) shift 2 ;;
        -T) shift ;;
        *) exit 2 ;;
    esac
done
case "$2" in
    *"/copy && cat > "* | *"/tree; }"*) kind= ;;      # the pieces of a copy, and the page put together from them: the copy stands in the log
    *host_build.sh*) kind=run ;;
    "tar -czf"*) kind=fetch ;;
    */records.part*) kind=records ;;
    *) kind=send ;;
esac
[ -z "$kind" ] || printf '%s\\n' "$kind" >> "$FAKE_HOST/ssh.log"
export HOME="$FAKE_HOST"
exec /bin/sh -c "$2"
'''
PUBLISH = r'''
import os
from pathlib import Path
import shutil

bucket = Path(os.environ["NIGHT_BUCKET"])
for source in sorted(Path("dist").iterdir(), key=lambda p: (p.name != "index.html", p.name)):
    if not source.is_file():
        continue
    shutil.copyfile(source, bucket / source.name)
    if source.name == "index.html" and (bucket.parent / "cut").exists() and b"by " in source.read_bytes():
        raise SystemExit(1)
'''


def executable(path, command):
    path.write_text(f"#!{sys.executable}\n" + command)
    path.chmod(0o700)


def revision(repo, label, seconds, *, stage=True):
    if stage:
        sh(repo, "git", "add", "results")
    stamp = f"{seconds} +0000"
    subprocess.run(["git", "commit", "-qm", label, "--allow-empty"], cwd=repo, check=True,
                   env=dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp))
    return dp.rev(str(repo), "HEAD")


def measurement(repo, label):
    folder = f"results/raw/{label}"
    write(os.path.join(repo, folder, "row"), label)
    write(os.path.join(repo, SUMMARY), f"{folder},{folder}/row,{label},2026-01-03T08:00:00Z,first,1\n", "a")


def git_bytes(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args])


def records_tree(repo, commit):
    files = {}
    for entry in git_bytes(repo, "ls-tree", "-rz", commit).decode().split("\0")[:-1]:
        info, path = entry.split("\t", 1)
        mode, _, blob = info.split()
        if path not in ("README.md", "FOLDERS.txt"):
            files[path] = (int(mode, 8) & stat.S_IXUSR, blob)
    return files


def records_contents(repo, tree):
    return {path: (mode, git_bytes(repo, "show", blob)) for path, (mode, blob) in tree.items()}


class Round(World):
    def __init__(self, tmp, mode):
        super().__init__(str(tmp), mode.replace(" ", "-"))
        self.here, self.tree = Path(self.dir), Path(self.page)
        self.records = self.here / "records"
        self.bucket = self.here / "bucket"
        self.bucket.mkdir()
        self.failing = self.here / "failing"
        self.failing.touch()
        self.state_path = Path(self.bench, dp.LOG_REL, page_job.STATE_NAME)
        self.ledger = self.state_path.with_name(dp.LEDGER_NAME)
        self.old_page = dp.rev(self.page, "HEAD")
        sh(self.here, "git", "init", "-q", "-b", "main", str(self.records))
        for key in ("user.name", "user.email", "commit.gpgsign"):
            sh(self.records, "git", "config", key, sh(self.bench, "git", "config", key))
        self.keys.update(page_records=str(self.records), page_host_jobs=1, page_host_quiet=None)
        self.set_keys(self.keys)
        self.epoch = 1_767_427_200
        self.histories = []
        self.env.update(NIGHT_BUCKET=str(self.bucket), NIGHT_FAIL=str(self.failing), PAGE_NIGHT_SEARCH="30")
        self.set_mode(mode)

    def set_mode(self, mode):
        self.mode = mode
        for key, special in (("NIGHT_RECORDS_FAIL", "rejected push"), ("NIGHT_FIRST_FAIL", "seed fallback")):
            self.env[key] = "1" if mode == special else ""

    def seed(self):
        for i, repo in enumerate((self.other, self.records)):
            write(os.path.join(repo, SUMMARY), HEAD)
            measurement(repo, f"old-{i}")
            old = revision(repo, "old", self.epoch + i)
            sh(repo, "git", "checkout", "-qb", "side")
            side = revision(repo, "side", self.epoch + i + 2, stage=False)
            sh(repo, "git", "checkout", "-q", "main")
            measurement(repo, f"seed-{i}")
            revision(repo, "seed", self.epoch + i + 5)
            stamp = f"{self.epoch + i + 7} +0000"
            subprocess.run(["git", "merge", "-q", "--no-ff", "-s", "ours", "-m", "join side", "side"],
                           cwd=repo, check=True, env=dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp))
            self.histories.append(dict(old=old, side=side, seed=dp.rev(str(repo), "HEAD")))
        sh(self.other, "git", "push", "-q", "origin", "main")
        status, log, _ = self.run(NIGHT_SEED_FILE="1" if self.mode == "round" else "")
        assert status == 0 and "published" in log, log

    def advance(self):
        for i, (repo, history) in enumerate(zip((self.other, self.records), self.histories)):
            for n, label in enumerate(("settled", "queued")):
                name = label if not i else f"records-{label}"
                if self.mode == "rejected push" and not i and label == "queued":
                    history[label] = history["settled"]
                elif self.mode == "helper only" and not i and label == "queued":
                    write(os.path.join(repo, "scripts/run_flags.py"), "enabled = False\n")
                    sh(repo, "git", "add", "scripts/run_flags.py")
                    history[label] = revision(repo, "helper only", self.epoch + 30, stage=False)
                else:
                    measurement(repo, name)
                    history[label] = revision(repo, name, self.epoch + 10 + n * 10 + i)
        sh(self.other, "git", "push", "-q", "origin", "main")

    def search(self, failed_log):
        with patch.object(sys, "stdin", io.StringIO(failed_log)), contextlib.redirect_stderr(io.StringIO()) as err:
            status, out, calls = self.run("--earlier", "search")
        return status, out, calls, err.getvalue()

    def selection(self, answer):
        selected = page_night.Selection.read(answer)
        bench, records = self.histories
        want = {
            "seed fallback": (bench["seed"], records["seed"]),
            "helper only": (bench["settled"], records["queued"]),
        }.get(self.mode, (bench["settled"], records["settled"]))
        assert (selected.bench, selected.records) == want, ("selected revisions", want, answer)
        assert answer.splitlines()[-1] == "checks\tcheck_aa", answer
        if self.mode == "helper only":
            assert not selected.waits, answer
            assert sh(self.other, "git", "diff", "--name-only", selected.bench, bench["queued"]) == "scripts/run_flags.py"
        return selected

    def cells(self, bench, records):
        bench_rows = git_bytes(self.other, "show", f"{bench}:{SUMMARY}")
        records_rows = git_bytes(self.records, "show", f"{records}:{SUMMARY}")
        return bench_rows + records_rows.split(b"\n", 1)[1]

    def site_files(self):
        return {p.name: p.read_bytes() for p in self.bucket.iterdir()}

    def page_files(self, commit):
        paths = sh(self.page_remote, "git", "ls-tree", "-r", "--name-only", commit, "--", "dist").splitlines()
        return {path.removeprefix("dist/"): git_bytes(self.page_remote, "show", f"{commit}:{path}") for path in paths}

    def assert_refreshed(self, log, notice, final_records, *, rebuilt=True):
        bench = self.histories[0]["queued"]
        good = self.state()["good"]
        assert good["bench"] == bench and good["records"] == final_records, good
        assert self.state()["publish"] is None
        assert notice not in (self.bucket / "index.html").read_text(), log
        assert not json.loads((self.bucket / "latest.json").read_text()).get("not_yet")
        if rebuilt:
            words = "the published page was built from an earlier state"
            assert words in log and words in self.rows()[-1]["note"], log
            assert words in sh(self.page_remote, "git", "log", "-1", "--format=%s", "main")
        expected = self.cells(bench, final_records)
        for name in FILES:
            committed = git_bytes(self.page_remote, "show", f"main:dist/{name}")
            published = (self.bucket / name).read_bytes()
            if name == "cells.csv":
                assert committed == expected, (self.mode, "refreshed Git CSV", expected, committed)
                assert published == expected, (self.mode, "refreshed bucket CSV", expected, published)
            else:
                assert committed == published, name
        print(f"{self.mode}: ordinary job published both tips, cleared the notice and matched every local object")


def notice_for(selected):
    day = datetime.datetime.fromtimestamp(selected.cutoff, datetime.timezone.utc)
    return f"This page holds the measurements that were in the benchmark by {day:%B} {day.day}, {day:%Y, %H:%M} UTC."


def install_host(w):
    tree = Path(w.page)
    checks = tuple(Path(name).stem for name in dp.PAGE_CHECKS)
    (tree / "host_fixture.py").write_text(f"FILES = {FILES!r}\nCHECKS = {checks!r}\n" + HOST)
    (tree / page_job.HOST_SCRIPT).write_text('exec "$FAKE_PY" "${0%/*}/../host_fixture.py" "$@"\n')
    commit_paths(w.page, "fixture host", page_job.HOST_SCRIPT, "host_fixture.py")
    (Path(w.dir) / "bin" / "ssh").write_text(SSH)


def install_publisher(w):
    (w.tree / "publish_fixture.py").write_text(PUBLISH)
    publisher, = (w.tree / "tools").glob("publish_*.sh")
    publisher.write_text('exec "$FAKE_PY" ./publish_fixture.py\n')
    commit_paths(w.page, "fixture publisher", "tools", "publish_fixture.py")


def search_with_bundle(w, log):
    sent = []
    ssh = page_job.Job.ssh

    def capture(job, command, *args, **kwargs):
        if " --search " in command:
            stream = kwargs["stdin"]
            sent.append(stream.read())
            stream.seek(0)
        return ssh(job, command, *args, **kwargs)

    with patch.object(page_job.Job, "ssh", capture):
        status, answer, calls, err = w.search(log)
    assert len(sent) == 1, (status, answer, calls, err)
    return status, answer, calls, err, sent[0]


def check_search_bundle(w, bundle, answer):
    records = w.histories[1]
    latest, baseline = records["queued"], records["seed"]
    dates = sh(w.records, "git", "log", "--first-parent", "--format=%H %ct", f"{baseline}^..{latest}")
    runs = Path(w.env["FAKE_HOST"], "runs", "page", "builds")
    failed = sorted(runs.iterdir())[-1] / "records"
    revisions = [line.split() for line in dates.splitlines()]
    archives = {commit: "-" if commit == latest else f"{commit[:9]}.tar.gz" for commit, _ in revisions}
    expected_index = "".join(f"{commit}\t{when}\t{archives[commit]}\n" for commit, when in revisions)
    with tarfile.open(fileobj=io.BytesIO(bundle)) as states:
        assert states.extractfile("states.tsv").read() == expected_index.encode(), ("search records index", expected_index)
        for commit, _ in revisions:
            tag = commit[:9]
            tree = records_tree(w.records, commit)
            blobs = "".join(f"{blob}\t{path}\n" for path, (_, blob) in sorted(tree.items())).encode()
            actual = states.extractfile(tag + ".blobs").read()
            assert actual == blobs, ("search blob list", commit, blobs, actual)
            if commit == records["settled"]:
                digest = hashlib.sha256(blobs).hexdigest()
                assert answer.splitlines()[0].split("\t")[-1] == digest, ("selected records digest", answer, digest)

            name = archives[commit]
            copy = w.here / "search-records" / tag
            shutil.copytree(failed, copy)
            if name != "-":
                for path in states.extractfile(tag + ".gone").read().decode().splitlines():
                    (copy / path).unlink()
                with tarfile.open(fileobj=states.extractfile(name)) as delta:
                    delta.extractall(copy, filter="data")
            expected = records_contents(w.records, tree)
            actual = {p.relative_to(copy).as_posix(): (p.stat().st_mode & stat.S_IXUSR, p.read_bytes())
                      for p in copy.rglob("*") if p.is_file()}
            assert actual == expected, ("records tree after applying search delta", commit, expected, actual)


def guard_cases(w, answer, older_run):
    bench, records = w.histories
    b, r = bench["settled"], records["settled"]
    good, held = w.state()["good"], w.state()["held"]
    selected = w.here / "candidate.tsv"
    state, rows = w.state_path.read_bytes(), w.ledger.read_bytes()

    def pair(first=b, second=r, cutoff=None):
        stamps = [int(sh(repo, "git", "show", "-s", "--format=%ct", sha))
                  for repo, sha in ((w.bench, first), (w.records, second))]
        fields = answer.splitlines()[0].split("\t")
        fields[1:4] = [first, str(max(stamps) if cutoff is None else cutoff), second]
        return "\t".join(fields) + "\n" + answer.split("\n", 1)[1]

    def refused(text, reason, **changes):
        w.change_state(**changes)
        before = w.state_path.read_bytes()
        selected.write_text(text)
        try:
            with contextlib.redirect_stderr(io.StringIO()) as err:
                status, out, calls = w.run("--earlier", str(selected))
            assert (status, out, calls, err.getvalue()) == (1, "", [], f"page held: {reason}\n"), (
                reason, status, out, calls, err.getvalue())
            assert w.state_path.read_bytes() == before and w.ledger.read_bytes() == rows, reason
        finally:
            w.state_path.write_bytes(state)

    broken = "the earlier selection has no valid state and failed checks"
    refused(answer.rstrip("\n"), broken)
    refused("other" + answer[5:], broken)
    refused(answer.replace("checks\t", "other\t"), broken)
    bad_wait = "the earlier selection has invalid waiting measurements"
    refused(answer.replace("waits\tresults/", "waits\tother/"), bad_wait)
    refused(answer.replace("run\t", "red\twrong\nrun\t"), bad_wait)
    fresh = "Start a fresh ordinary run to record the failed host run."
    no_id = f"the state has no failed host run ID. {fresh}"
    refused(answer, no_id, held=None)
    refused(answer, no_id, held={key: value for key, value in held.items() if key != "run"})
    refused(answer.replace(f"run\t{held['run']}\n", ""),
            f"the earlier selection has no failed host run ID. {fresh}")
    refused(answer.replace(f"run\t{held['run']}\n", f"run\t{older_run}\n"),
            f"the earlier selection is for a different failed host run. {fresh}")
    refused(answer, "there is no published baseline and failed host check to use", good=None)
    refused(answer, "there is no published baseline and failed host check to use",
            held=dict(held, why="page push failed; check the page repository"))
    refused(answer, "the latest revisions moved since the failed build", held=dict(held, bench=b))
    refused(answer, "the latest revisions moved since the failed build", held=dict(held, records=r))
    refused(answer, "the published baseline changed since the failed build", good=dict(good, commit=w.old_page))
    refused(answer, "the page's code changed since the failed build", held=dict(held, page=w.old_page))
    fields = answer.splitlines()[0].split("\t")
    fields[3:] = ["-", "-"]
    refused("\t".join(fields) + "\n" + answer.split("\n", 1)[1],
            "the selected records do not match today's records configuration")
    refused(answer, "the records history has no comparable published and current revisions", good=dict(good, records=None))
    for name, history, other in (("bench", bench, records), ("records", records, bench)):
        first = name == "bench"
        for label, why in (("side", "is not on today's first-parent history"),
                           ("old", "is older than the published page")):
            text = pair(history[label], other["settled"]) if first else pair(other["settled"], history[label])
            refused(text, f"the selected {name} revision {why}")
        refused(answer, f"the published {name} revision is not on today's first-parent history",
                good=dict(good, **{name: history["side"]}))
    refused(pair(bench["queued"], records["queued"]), "both selected inputs are today's newest")
    refused(pair(cutoff=w.epoch), "the earlier cutoff does not match the selected commits")
    coexist = "both revisions must have been current at the cutoff"
    refused(pair(b, records["queued"]), coexist)
    refused(pair(bench["seed"], r), coexist)
    refused(pair(bench["queued"], records["seed"]), coexist)

    host, why = dp.page_host(w.bench)
    assert not why
    job = page_job.Job(w.bench, host, dp.load_switch(os.path.join(w.bench, dp.SWITCH_REL)))
    for text in (pair(bench["queued"], r), pair(b, records["seed"])):
        choice = page_night.Selection.read(text)
        page_night.inputs(job, choice)
        assert choice.current == (bench["queued"], held["page"], records["queued"])
    print("Invalid selections left state and logs unchanged. Valid selections passed.")


def search_guards(w, log, older_log, answer):
    state, rows = w.state_path.read_bytes(), w.ledger.read_bytes()
    missing = "the ordinary job did not log the current failed host run"

    def refused(failed_log, reason, calls):
        got = w.search(failed_log)
        assert got == (1, "", calls, f"page held: {reason}\n"), (reason, got)
        assert w.state_path.read_bytes() == state and w.ledger.read_bytes() == rows, reason

    refused("", missing, [])
    refused(older_log, missing, [])
    refused(log + older_log, missing, [])
    held = w.state()["held"]
    ssh = page_job.Job.ssh
    commands = []

    def capture(job, command, *args, **kwargs):
        commands.append(command)
        return ssh(job, command, *args, **kwargs)

    with patch.object(page_job.Job, "ssh", capture):
        got = w.search(older_log + log)
    assert got == (0, answer, ["run"], "") and len(commands) == 1 and (
        f"/builds/{held['run']}/tree/tools/host_build.sh" in commands[0]), ("last logged ID", got, commands)
    assert w.state_path.read_bytes() == state and w.ledger.read_bytes() == rows
    refused(log.replace(w.histories[0]["queued"][:9], "000000000"), missing, [])
    try:
        w.change_state(held={key: value for key, value in held.items() if key != "run"})
        got = w.search(log)
        assert got == (1, "", [], "page held: the state has no failed host run ID. "
                       "Start a fresh ordinary run to record the failed host run.\n"), got
    finally:
        w.state_path.write_bytes(state)
    for status, reply, reason in (
        (None, "", "the host search timed out"),
        (3, "NOT FOUND: out of time\n", "the host search timed out"),
        (3, "NOT FOUND: every pair failed\n", "the host found no passing earlier state"),
        (3, "other\n", "the host search stopped (exit 3)"),
        (1, "", "the host search stopped (exit 1)"),
        (0, "", "the host search reply was incomplete"),
    ):
        def interrupted(job, command, *args, **kwargs):
            assert " --search " in command, command
            return status, reply, ""

        with patch.object(page_job.Job, "ssh", interrupted):
            refused(log, reason, [])

    def chopped(job, command, *args, **kwargs):
        status, reply, err = ssh(job, command, *args, **kwargs)
        assert status == 0 and reply.endswith("END-SEARCH\n"), (status, reply, err)
        return status, reply.removesuffix("END-SEARCH\n"), err

    with patch.object(page_job.Job, "ssh", chopped):
        refused(log, "the host search reply was incomplete", ["run"])
    def malformed(job, command, *args, **kwargs):
        status, reply, err = ssh(job, command, *args, **kwargs)
        assert status == 0 and reply.startswith("state\t"), (status, reply, err)
        return status, reply.replace("state\t", "other\t", 1), err

    with patch.object(page_job.Job, "ssh", malformed):
        refused(log, "the earlier selection has no valid state and failed checks", ["run"])
    print("search guards held stale runs, failed searches and incomplete or invalid replies")


def entry_guards(w, candidate):
    state, rows = w.state_path.read_bytes(), w.ledger.read_bytes()

    with contextlib.redirect_stderr(io.StringIO()) as err:
        try:
            w.run("--e", str(candidate))
        except SystemExit as error:
            assert error.code == 2 and "unrecognized arguments: --e" in err.getvalue(), err.getvalue()
        else:
            raise AssertionError("abbreviated option was accepted")

    def refused(reason):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            got = w.run("--earlier", str(candidate))
        assert got == (1, "", []), (reason, got)
        assert err.getvalue() == f"page held: {reason}\n", err.getvalue()
        assert w.state_path.read_bytes() == state and w.ledger.read_bytes() == rows

    for switch in ("push_page", "publish", "page_repo"):
        w.switch(**{switch: False})
        try:
            refused("the earlier build needs the page host, push and publication enabled")
        finally:
            w.switch()
    w.set_keys({})
    try:
        refused("the earlier build needs the page host, push and publication enabled")
    finally:
        w.set_keys(w.keys)
    lock = Path(w.clone + ".lock")
    lock.unlink()
    try:
        refused("cannot use the page job lock")
        assert not lock.exists()
    finally:
        lock.touch()
    with lock.open("r+") as stream:
        page_job.fcntl.flock(stream, page_job.fcntl.LOCK_EX | page_job.fcntl.LOCK_NB)
        refused("another page job runs")
    print("entry guards required the enabled job and its lock")


def build_guards(w, candidate):
    state, rows = w.state_path.read_bytes(), w.ledger.read_bytes()
    page, bench, records = (dp.rev(repo, branch) for repo, branch in
                            ((w.page_remote, "main"), (w.bench_remote, "main"), (w.records, "HEAD")))
    original = page_job.Job.step
    ssh = page_job.Job.ssh
    moves = ((w.bench_remote, "refs/heads/main", bench, w.histories[0]["side"], "send"),
             (w.page_remote, "refs/heads/main", page, w.old_page, "send"),
             (w.records, "HEAD", records, w.histories[1]["side"], "send"),
             (w.records, "HEAD", records, w.histories[1]["side"], "send records"))

    def reset():
        w.state_path.write_bytes(state)
        w.ledger.write_bytes(rows)

    for repo, ref, tip, moved, step in moves:
        def move(job, name):
            original(job, name)
            if name == step:
                sh(repo, "git", "update-ref", ref, moved, tip)

        try:
            with patch.object(page_job.Job, "step", move):
                status, log, calls = w.run("--earlier", str(candidate))
            assert status == 1 and "today's inputs moved before the earlier build" in log, (step, repo, log)
            assert calls == ([] if step == "send" else ["send"]), (step, calls)
            assert dp.rev(w.page_remote, "main") == (moved if repo == w.page_remote else page)
        finally:
            sh(repo, "git", "update-ref", ref, tip)
            reset()

    def move_after_records(job, command, *args, **kwargs):
        result = ssh(job, command, *args, **kwargs)
        if "/records.part" in command:
            sh(w.records, "git", "update-ref", "HEAD", w.histories[1]["side"], records)
        return result

    try:
        with patch.object(page_job.Job, "ssh", move_after_records):
            status, log, calls = w.run("--earlier", str(candidate))
        assert status == 1 and "today's inputs moved before the earlier build" in log, ("records moved before the selection was sent", log)
        assert calls == ["send", "records"] and dp.rev(w.page_remote, "main") == page, calls
    finally:
        sh(w.records, "git", "update-ref", "HEAD", records)
        reset()

    sent = []

    def cut_manifest(job, command, *args, **kwargs):
        if command.endswith("/earlier.tsv"):
            sent.append(kwargs["stdin"].read().decode())
            return 1, "", ""
        return ssh(job, command, *args, **kwargs)

    with patch.object(page_job.Job, "ssh", cut_manifest):
        status, log, calls = w.run("--earlier", str(candidate))
    assert sent == [page_night.Selection.read(candidate.read_text()).manifest], ("manifest sent to the host", sent)
    assert status == 1 and "the earlier state did not reach the page host" in log, log
    assert calls == ["send", "records"], calls
    assert dp.rev(w.page_remote, "main") == page
    reset()

    site = w.site_files()

    def assert_held(reason, *args, **env):
        status, log, _ = w.run(*(args or ("--earlier", str(candidate))), **env)
        assert status == 1 and sum(reason in line for line in log.splitlines()) == 1, (reason, env, status, log)
        assert dp.rev(w.page_remote, "main") == page and w.site_files() == site, env
        reset()

    real_git = dp.git
    shared_git = cache(real_git)

    def fixed_inputs(repo, *args, **kwargs):
        # The host faults below all use the same revisions. Fetches and archives still run each time.
        if args[0] in {"log", "diff", "merge-base", "ls-remote", "rev-parse", "rev-list"} and "index" not in kwargs:
            return shared_git(repo, *args, **kwargs)
        return real_git(repo, *args, **kwargs)

    with patch.object(dp, "git", fixed_inputs):
        cutoff = "the page does not have the expected cutoff notice"
        for fault in ("wrong cutoff", "missing notice", "duplicate notice", "extra cutoff"):
            assert_held(cutoff, NIGHT_BUILD_FAULT=fault)
        notice = notice_for(page_night.Selection.read(candidate.read_text()))
        assert_held(cutoff, "--again", NIGHT_NOTICE=notice, NIGHT_FAIL="")
        for fault in ("duplicate end", "cut end"):
            assert_held("no end mark from the page host", NIGHT_BUILD_FAULT=fault)
        assert_held("the page host's run ended with exit 0, rc=1", NIGHT_BUILD_FAULT="bad end status")
        assert_held("extra or repeated step", NIGHT_BUILD_FAULT="duplicate check")
        assert_held("the steps that ran there are not the page repo's: check_aa", NIGHT_BUILD_FAULT="missing check")
        assert_held("failed on the page host: check_aa", NIGHT_BUILD_FAULT="failed check")

        program = w.here / "last-look"
        executable(program, 'import sys\nprint(open(sys.argv[1]).read())\nsys.exit(1)\n')
        w.set_keys(dict(w.keys, page_last_look=str(program)))
        try:
            assert_held("the last look stopped the page (exit 1)")
            executable(program, "import time\ntime.sleep(60)\n")
            with patch.object(page_job, "LOOK_LIMIT_S", 0.1):
                assert_held("the last look stopped the page (exit 124)")
        finally:
            w.set_keys(w.keys)

    def change_after_commit(job, name):
        original(job, name)
        if name == "publish":
            with (Path(job.work) / "page" / "dist" / "index.html").open("a") as index:
                index.write("changed after commit\n")

    with patch.object(page_job.Job, "step", change_after_commit):
        status, log, _ = w.run("--earlier", str(candidate))
    pushed = dp.rev(w.page_remote, "main")
    assert pushed != page, (pushed, page, log)
    assert w.site_files() == site, ("changed file reached the site", log)
    assert status == 1 and "not published: a file of the page commit changed on this machine" in log, log
    sh(w.page_remote, "git", "update-ref", "refs/heads/main", page, pushed)
    reset()
    print("build guards refused changed inputs, broken host replies, failed checks and changed upload bytes")
    print("a failed last look prevented publication")


def retry_guard(w):
    bench, records = w.histories
    page = dp.rev(w.page_remote, "main")
    state, rows = w.state_path.read_bytes(), w.ledger.read_bytes()
    publish, step = page_job.Job.publish, page_job.Job.step
    steps = []

    def advance_after_publish(job, *args):
        publish(job, *args)
        sh(w.bench_remote, "git", "update-ref", "refs/heads/main", bench["settled"], bench["queued"])

    def remember(job, name):
        steps.append(name)
        step(job, name)

    def poison_after_publish(job, *args):
        publish(job, *args)
        # A previous archive can have the same records revision. Require a fresh pack anyway.
        with tarfile.open(Path(job.work, "records.tar.gz"), "w:gz"):
            pass

    send = page_job.Job.send
    sent = []

    def capture_records(job, path, there, after):
        if "/records.part" in after:
            with tarfile.open(path) as pack:
                sent.append({m.name: (m.mode & stat.S_IXUSR, pack.extractfile(m).read()) for m in pack if m.isfile()})
            return 1, ""
        return send(job, path, there, after)

    sh(w.records, "git", "update-ref", "HEAD", records["seed"], records["queued"])
    try:
        status, log, _ = w.run()
        assert status == 1 and "failed on the page host: check_aa" in log, log
        status, answer, _, err = w.search(log)
        assert status == 0 and not err, (status, err)
        candidate = w.here / "after-retry.tsv"
        candidate.write_text(answer)
        w.change_state(publish={"commit": w.state()["good"]["commit"]})
        with patch.object(page_job.Job, "publish", advance_after_publish), patch.object(page_job.Job, "step", remember):
            status, log, calls = w.run("--earlier", str(candidate))
        assert status == 1 and "today's inputs moved before the earlier build" in log, log
        assert "published" in log and not calls and "send" not in steps, (log, calls, steps)
        assert dp.rev(w.page_remote, "main") == page
        sh(w.bench_remote, "git", "update-ref", "refs/heads/main", bench["queued"], bench["settled"])

        w.change_state(publish={"commit": w.state()["good"]["commit"]})
        with patch.object(page_job.Job, "publish", poison_after_publish), patch.object(page_job.Job, "send", capture_records):
            status, log, _ = w.run("--earlier", str(candidate))
        expected = records_contents(w.records, records_tree(w.records, records["seed"]))
        assert sent == [expected], ("records archive sent after an unchanged-tip retry", expected, sent, log)
        assert status == 1 and "published" in log and "the records did not reach the page host" in log, log
    finally:
        sh(w.bench_remote, "git", "update-ref", "refs/heads/main", bench["queued"])
        sh(w.records, "git", "update-ref", "HEAD", records["queued"])
        w.state_path.write_bytes(state)
        w.ledger.write_bytes(rows)
    print("after retrying a pending publication, the earlier job refused moved revisions and repacked unchanged records")


def recover_after_push(w, candidate, page, notice):
    class PowerCut(BaseException):
        pass

    push = dp.push

    def stop_after_push(*args, **kwargs):
        result = push(*args, **kwargs)
        assert result.startswith("pushed"), result
        # Bypass the job's exception handler before it can record the completed push.
        raise PowerCut

    with patch.object(dp, "push", stop_after_push):
        try:
            w.run("--earlier", str(candidate))
        except PowerCut:
            pass
        else:
            raise AssertionError("the earlier job did not reach the push")

    commit = sh(w.page_remote, "git", "rev-parse", "main")
    state = w.state()
    assert commit != page and state["pushing"]["commit"] == commit, state
    assert notice not in (w.bucket / "index.html").read_text(), state
    status, log, _ = w.run()
    assert f"publishing {commit[:8]}, which was pushed before" in log, ("earlier commit upload after push was cut off", state, log)
    assert status == 1 and "failed on the page host: check_aa" in log, log
    for name in FILES:
        assert (w.bucket / name).read_bytes() == git_bytes(w.page_remote, "show", f"{commit}:dist/{name}"), (commit, name, log)
    assert w.state()["publish"] is None and w.state()["pushing"] is None, w.state()


@contextlib.contextmanager
def save_round(w):
    with tempfile.TemporaryDirectory(dir=w.here.parent) as saved:
        checkpoint = Path(saved) / "world"
        shutil.copytree(w.here, checkpoint)
        mode, env, histories, ahead, last = w.mode, w.env.copy(), [h.copy() for h in w.histories], w.ahead, w.last

        def restore():
            shutil.rmtree(w.here)
            shutil.copytree(checkpoint, w.here)
            w.mode, w.env, w.histories = mode, env.copy(), [h.copy() for h in histories]
            w.ahead, w.last = ahead, last

        yield restore


def seeded_round(tmp, mode):
    w = Round(tmp, mode)
    install_host(w)
    install_publisher(w)
    w.seed()
    return w


def round_trip(tmp, mode, *, world=None):
    w = world or seeded_round(tmp, mode)
    w.set_mode(mode)
    seed_site = w.site_files()
    w.advance()
    page = dp.rev(w.page_remote, "main")
    status, log, _ = w.run()
    assert status == 1 and "failed on the page host: check_aa" in log, log
    bench, records = w.histories
    if mode == "round":
        older_log = log
        older = w.state()["held"]
        assert older.get("run") and older["run"] in older_log, ("saved failed run ID", older, older_log)
        write(os.path.join(w.records, "results/raw/records-settled/row"), "corrected raw measurement")
        records["queued"] = revision(w.records, "correct an existing raw measurement", w.epoch + 22)
        status, log, _ = w.run()
        assert status == 1 and "failed on the page host: check_aa" in log, log
        held = w.state()["held"]
        assert held["run"] in log and held["run"] != older["run"], (older, held)
        assert (held["bench"], held["page"]) == (older["bench"], older["page"])
        assert held["records"] != older["records"]
    held = w.state()["held"]
    assert (held["bench"], held["records"], held["page"]) == (bench["queued"], records["queued"], page), held

    before, rows = w.state_path.read_bytes(), w.ledger.read_bytes()
    if mode == "round":
        status, answer, calls, err, bundle = search_with_bundle(w, log)
    else:
        status, answer, calls, err = w.search(log)
    assert status == 0 and not err and calls == ["run"], (status, answer, calls, err)
    assert w.state_path.read_bytes() == before and w.ledger.read_bytes() == rows
    selected = w.selection(answer)
    assert selected.run == held["run"], ("selection saved failed run ID", answer, held)
    cutoff = {"helper only": 21, "seed fallback": 8}.get(w.mode, 11)
    assert selected.cutoff == w.epoch + cutoff, answer
    waiting = {"round": 2, "failed upload": 2, "seed fallback": 4, "helper only": 0, "rejected push": 1}
    assert selected.waits == waiting[w.mode], answer
    candidate = w.here / "selected.tsv"
    candidate.write_text(answer)
    if mode == "round":
        check_search_bundle(w, bundle, answer)
        # These admission cases share the same Git inputs.
        with patch.object(dp, "git", cache(dp.git)):
            guard_cases(w, answer, older["run"])
            search_guards(w, log, older_log, answer)
            entry_guards(w, candidate)
        build_guards(w, candidate)
        retry_guard(w)
    if mode == "failed upload":
        (w.here / "cut").touch()
    hook = Path(w.page_remote, "hooks", "pre-receive")
    if mode == "rejected push":
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)

    notice = notice_for(selected)
    if mode == "helper only":
        recover_after_push(w, candidate, page, notice)
    else:
        status, log, _ = w.run("--earlier", str(candidate))
        if w.mode == "seed fallback":
            assert "building: an earlier state selected by the page host" in log, ("rebuild of the published revisions", log)
        assert status == int(mode in ("failed upload", "rejected push")), (mode, log)
    final_records = records["queued"]
    if mode == "rejected push":
        assert "page push failed" in log, log
        assert dp.rev(w.page_remote, "main") == page
        assert notice not in (w.bucket / "index.html").read_text()
        state = w.state()
        assert state["publish"] is None, ("rejected push queued an upload", state)
        assert state["held"]["whole"] is None, ("rejected push kept the earlier build", state)
        hook.unlink()
        sh(w.records, "git", "checkout", "-q", "--detach", selected.records)
        final_records = selected.records
    else:
        good = w.state()["good"]
        assert (good["bench"], good["records"], good["page"]) == (selected.bench, selected.records, None), ("state of the earlier page", good)
        assert sh(w.page_remote, "git", "rev-parse", "main^") == page
        assert good["commit"] == dp.rev(w.page_remote, "main")
        subject = sh(w.page_remote, "git", "log", "-1", "--format=%s", "main")
        assert subject.startswith(f"dist: earlier page at bench {selected.bench} "
                                  f"(refresh from the bench at {'0' * 40})"), ("earlier page subject", subject)
        assert notice in (w.bucket / "index.html").read_text()
        assert notice.encode() in git_bytes(w.page_remote, "show", "main:dist/index.html"), notice
        expected = w.cells(selected.bench, selected.records)
        assert git_bytes(w.page_remote, "show", "main:dist/cells.csv") == expected, expected
        if mode == "failed upload":
            assert w.state()["publish"]["commit"] == good["commit"] and "publish failed" in log, ("queued page commit", log)
            earlier_site = w.page_files(good["commit"])
            assert w.site_files() == {**seed_site, "index.html": earlier_site["index.html"]}
            assert seed_site["cells.csv"] != earlier_site["cells.csv"]
            assert seed_site["latest.json"] != earlier_site["latest.json"]
            (w.here / "cut").unlink()
        elif mode == "round":
            assert w.state()["publish"] is None and "the earlier page was published" in log, log
            assert json.loads((w.bucket / "latest.json").read_text())["not_yet"] == notice
            assert "seed-only.txt" not in w.page_files("main"), "obsolete generated file is still in Git"
            assert w.site_files() == {**seed_site, **w.page_files("main")}
        elif mode == "seed fallback":
            assert w.site_files() == w.page_files("main"), "the earlier page at the baseline revisions reached the site"

    if mode == "failed upload":
        replace_partial_upload(w, notice, good["commit"])
        return

    w.failing.unlink()
    w.ahead += 86_400
    status, log, _ = w.run()
    assert status == 0 and "published" in log, (mode, log)
    if mode == "rejected push":
        assert "on the page host" in log, log
    w.assert_refreshed(log, notice, final_records, rebuilt=mode != "rejected push")


def replace_partial_upload(w, notice, queued):
    partial = w.site_files()
    measurement(w.records, "after-cut")
    records = revision(w.records, "new records after the upload failed", w.epoch + 45)
    w.failing.unlink()
    w.ahead += page_job.RETRY_S + 1
    uploads = []
    sites_before_packing = []
    publish, pack_records = page_job.Job.publish, page_job.Job.pack_records

    def observe_upload(job, sha, *args):
        uploads.append(sha)
        return publish(job, sha, *args)

    def observe_archive(job, commit):
        sites_before_packing.append((commit, w.site_files()))
        return pack_records(job, commit)

    with patch.object(page_job.Job, "publish", observe_upload), patch.object(page_job.Job, "pack_records", observe_archive):
        status, log, calls = w.run()
    assert queued not in uploads, ("the queued page was uploaded after its records changed", uploads, log)
    assert sites_before_packing == [(records, partial)], ("packed the newest records before uploading", sites_before_packing, log)
    assert status == 0 and calls == ["send", "records", "run", "fetch"], (status, calls, log)
    newest = dp.rev(w.page_remote, "main")
    assert newest != queued and uploads == [newest], ("the newer page reached the site", newest, uploads, log)
    assert w.site_files() == w.page_files(newest), ("the newer page replaced all partially uploaded files", log)
    w.assert_refreshed(log, notice, records)


def temporary_root():
    for parent in (os.getenv("TMPDIR"), os.getenv("TEMP"), os.getenv("TMP"), "/tmp", "/var/tmp", os.getcwd()):
        if not parent:
            continue
        parent = os.path.realpath(parent)
        # page_host() requires the paths below the temporary root to use these characters.
        if ".." in parent or not re.fullmatch(r"/[A-Za-z0-9._/-]*", parent):
            continue
        try:
            return tempfile.TemporaryDirectory(prefix="small-night-", dir=parent)
        except OSError:
            continue
    raise RuntimeError("no writable temporary directory has a path usable by the page job")


if __name__ == "__main__":
    os.environ.update(GIT_ALLOW_PROTOCOL="file", PYTHONDONTWRITEBYTECODE="1")
    with temporary_root() as tmp, patch.object(tempfile, "tempdir", tmp):
        os.environ["TMPDIR"] = tmp
        round_trip(tmp, "round")
        seed = seeded_round(tmp, "failed upload")
        with save_round(seed) as restore:
            round_trip(tmp, "helper only", world=seed)
            restore()
            round_trip(tmp, "rejected push", world=seed)
            restore()
            round_trip(tmp, "seed fallback", world=seed)
            restore()
            round_trip(tmp, "failed upload", world=seed)
