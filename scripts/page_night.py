"""One search on the page host, and the read-only admission checks for its answer."""

import datetime
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass

import dashboard_post as dp

SHA = r"[0-9a-f]{40}"
CHECK = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
FOLDER = r"results/(?:raw|trials)/[A-Za-z0-9][\w.+-]*"
RUN = r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{9}-[0-9a-f]{9}"
STATE = rf"state\t({SHA})\t([0-9]{{9,10}})\t(?:({SHA})\t[0-9a-f]{{64}}|-\t-)"
FRESH_RUN = "Start a fresh ordinary run to record the failed host run."


class Refused(Exception):
    """The search or its answer cannot be used."""


def git(repo, *args):
    code, text = dp.git(repo, *args, timeout=120)
    if code:
        raise Refused("cannot read the current Git inputs")
    return text.strip()


def tip(repo):
    return git(repo, "ls-remote", "--exit-code", "origin", "refs/heads/main").split()[0]


def history(repo, first, last, name, selected=None):
    if not first or not last:
        if first is None and last is None and selected is None:
            return []
        raise Refused(f"the {name} history has no comparable published and current revisions")
    line = git(repo, "log", "--first-parent", "--format=%H %ct", last).splitlines()
    commits = [row.split()[0] for row in line]
    if selected and selected not in commits:
        raise Refused(f"the selected {name} revision is not on today's first-parent history")
    if first not in commits:
        raise Refused(f"the published {name} revision is not on today's first-parent history")
    end = commits.index(first)
    if selected and commits.index(selected) > end:
        raise Refused(f"the selected {name} revision is older than the published page")
    return [(sha, int(stamp)) for sha, stamp in (row.split() for row in line[:end + 1])]


@dataclass
class Selection:
    bench: str
    records: str
    cutoff: int
    manifest: str
    waits: int
    run: str
    current: tuple = ()

    @classmethod
    def read(cls, text):
        lines = text.splitlines()
        state = re.fullmatch(STATE, lines[0]) if lines else None
        if not text.endswith("\n") or not state or not re.fullmatch(rf"checks(?:\t{CHECK})+", lines[-1]):
            raise Refused("the earlier selection has no valid state and failed checks")
        run = re.fullmatch(rf"run\t({RUN})", lines[-2]) if len(lines) > 2 else None
        if not run:
            raise Refused(f"the earlier selection has no failed host run ID. {FRESH_RUN}")
        waits = [line for line in lines[1:-2] if re.fullmatch(rf"waits\t{FOLDER}", line)]
        later = lines[1 + len(waits):-2]
        if lines[1:1 + len(waits)] != waits or (later and
                (len(later) != 1 or not re.fullmatch(rf"red\t{SHA}\t(?:{SHA}|-)(?:\t{FOLDER})*", later[0]))):
            raise Refused("the earlier selection has invalid waiting measurements")
        return cls(state[1], state[3], int(state[2]), "\n".join(lines[:-2]) + "\n", len(waits), run[1])

    def matches(self, bench, page, records):
        return self.current == (bench, page, records)

    def still_current(self, job, *, records_only=False):
        try:
            bench, page, records = self.current
            repo = job.host["records"]
            head = git(repo, "--git-dir=.git", "rev-parse", "--verify", "HEAD^{commit}") if repo else None
            return head == records and (records_only or (tip(job.top) == bench and tip(job.clone) == page))
        except (Refused, OSError, IndexError):
            return False

    def send(self, job, there):
        with tempfile.TemporaryFile() as stream:
            stream.write(self.manifest.encode("utf-8"))
            stream.seek(0)
            code, _, _ = job.ssh(f"umask 077; cat > {there}/earlier.tsv", 120, stdin=stream)
        return code == 0

    def notice(self):
        day = datetime.datetime.fromtimestamp(self.cutoff, datetime.timezone.utc)
        return f"This page holds the measurements that were in the benchmark by {day:%B} {day.day}, {day:%Y, %H:%M} UTC."


def inputs(job, selection=None):
    good, held = (job.state.get(key) or {} for key in ("good", "held"))
    if not held.get("run"):
        raise Refused(f"the state has no failed host run ID. {FRESH_RUN}")
    if selection and selection.run != held["run"]:
        raise Refused(f"the earlier selection is for a different failed host run. {FRESH_RUN}")
    if (not re.fullmatch(SHA, good.get("bench") or "") or not re.fullmatch(SHA, good.get("commit") or good.get("page") or "")
            or not re.fullmatch(SHA, held.get("page") or "") or not held.get("why", "").startswith("failed on the page host: ")):
        raise Refused("there is no published baseline and failed host check to use")
    bench, page = tip(job.top), tip(job.clone)
    repo = job.host["records"]
    records = git(repo, "--git-dir=.git", "rev-parse", "--verify", "HEAD^{commit}") if repo else None
    if (bench, records) != (held.get("bench"), held.get("records")):
        raise Refused("the latest revisions moved since the failed build")
    def distribution(commit):
        return git(job.clone, "log", "-1", "--format=%H", commit, "--", "dist")

    if distribution(page) != (good.get("commit") or distribution(good["page"])):
        raise Refused("the published baseline changed since the failed build")
    if dp.git(job.clone, "diff", "--quiet", held["page"], page, "--", ".", ":(exclude)dist")[0]:
        raise Refused("the page's code changed since the failed build")
    if selection and bool(selection.records) != bool(records):
        raise Refused("the selected records do not match today's records configuration")
    bench_history = history(job.top, good["bench"], bench, "bench", selection.bench if selection else None)
    records_history = history(repo, good.get("records"), records, "records", selection.records if selection else None)
    if selection:
        if (selection.bench, selection.records) == (bench, records):
            raise Refused("both selected inputs are today's newest")
        dates = dict(bench_history + records_history)
        if selection.cutoff != max(dates[selection.bench], dates.get(selection.records, 0)):
            raise Refused("the earlier cutoff does not match the selected commits")
        for side, chosen in ((bench_history, selection.bench), (records_history, selection.records)):
            if not side:
                continue
            active, since = None, 0
            for commit, when in reversed(side):
                since = max(since, when)
                if since > selection.cutoff:
                    break
                active = commit if when == since else None
            if active != chosen:
                raise Refused("both revisions must have been current at the cutoff")
        selection.current = bench, page, records
    return good, held, bench_history, records_history


def record_tree(repo, sha):
    code, data = dp.git(repo, "--git-dir=.git", "ls-tree", "-rz", "--full-tree", sha)
    if code:
        raise Refused("cannot read an earlier records tree")
    files = {}
    for entry in data.removesuffix("\0").split("\0"):
        info, path = entry.split("\t", 1)
        mode, kind, blob = info.split()
        if path in ("README.md", "FOLDERS.txt"):
            continue
        if kind != "blob" or mode not in ("100644", "100755") or re.search(r'[\x00-\x1f"\\]', path):
            raise Refused("an earlier records tree contains an unsupported file")
        files[path] = (blob, int(mode, 8))
    return files


def deltas(repo, records_history, stream):
    """Send only changed files and deletions relative to the failed run's records."""
    head = record_tree(repo, records_history[0][0])
    seen, index = set(), []
    with tarfile.open(fileobj=stream, mode="w:gz", compresslevel=1) as bundle, subprocess.Popen(
            ["git", "-C", repo, "--git-dir=.git", "cat-file", "--batch"],
            env=dp.git_env(GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1"),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as blobs:
        def add_text(name, text):
            data = text.encode("utf-8")
            member = tarfile.TarInfo(name)
            member.size = len(data)
            bundle.addfile(member, io.BytesIO(data))

        try:
            for n, (commit, when) in enumerate(records_history):
                tag = commit[:9]
                if tag in seen:
                    raise Refused("two records revisions have the same abbreviated commit")
                seen.add(tag)
                files = record_tree(repo, commit) if n else head
                add_text(tag + ".blobs", "".join(f"{blob}\t{path}\n" for path, (blob, _) in sorted(files.items())))
                archive = f"{tag}.tar.gz" if n else "-"
                index.append(f"{commit}\t{when}\t{archive}\n")
                if not n:
                    continue
                add_text(tag + ".gone", "".join(f"{path}\n" for path in sorted(head.keys() - files.keys())))
                with tempfile.TemporaryFile() as delta:
                    with tarfile.open(fileobj=delta, mode="w:gz", compresslevel=1) as pack:
                        for path, (blob, mode) in sorted(files.items()):
                            if head.get(path) == (blob, mode):
                                continue
                            blobs.stdin.write((blob + "\n").encode("ascii"))
                            blobs.stdin.flush()
                            hdr = blobs.stdout.readline().split()
                            if len(hdr) != 3 or hdr[:2] != [blob.encode("ascii"), b"blob"] or int(hdr[2]) > 50_000_000:
                                raise Refused("cannot pack an earlier record")
                            member = tarfile.TarInfo(path)
                            member.size, member.mode = int(hdr[2]), mode
                            pack.addfile(member, blobs.stdout)
                            if blobs.stdout.read(1) != b"\n":
                                raise Refused("cannot read the complete earlier record")
                    member = tarfile.TarInfo(archive)
                    member.size = delta.tell()
                    delta.seek(0)
                    bundle.addfile(member, delta)
            add_text("states.tsv", "".join(index))
        finally:
            blobs.stdin.close()
            blobs.stdout.close()


def search(job, failed_log):
    good, held, _, records_history = inputs(job)
    runs = re.findall(rf"^\[[^\]\n]+\] (?:post: )?build ({RUN}) on the page host$", failed_log, re.M)
    run = runs[-1] if runs else None
    if run != held["run"]:
        raise Refused("the ordinary job did not log the current failed host run")
    folder = job.host["folder"]
    base = '"$HOME"' + folder[1:] if folder.startswith("~") else folder
    there = f"{base}/builds/{run}"
    limit = int(os.environ.get("PAGE_NIGHT_SEARCH", "2400"))
    settings = f"PAGE_SEARCH_LIMIT={limit} JOBS={job.host['jobs']}"
    if job.host["quiet"]:
        settings += f" PAGE_BUILD_QUIET={job.host['quiet']}"
    script = f"{settings} bash {there}/tree/tools/host_build.sh --search {good['bench']}"
    args = f"{base} {run} {held['page']} {held['bench']}"
    finish = " && echo END-SEARCH"
    if records_history:
        with tempfile.TemporaryFile() as stream:
            deltas(job.host["records"], records_history, stream)
            stream.seek(0)
            cmd = (f'umask 077; d=$(mktemp -d {there}/.states.XXXXXX) || exit 4; '
                   'trap \'rm -rf -- "$d"\' EXIT; tar -xzf - -C "$d" || exit 4; '
                   f'{script} "$d" {args}')
            code, result, _ = job.ssh(cmd + finish, limit, stdin=stream)
    else:
        code, result, _ = job.ssh(f"{script} - {args}" + finish, limit)
    if code == 3 and re.fullmatch(r"NOT FOUND: [^\r\n]+\n?", result):
        if result.startswith("NOT FOUND: out of time"):
            raise Refused("the host search timed out")
        raise Refused("the host found no passing earlier state")
    if code != 0:
        raise Refused("the host search timed out" if code is None else f"the host search stopped (exit {code})")
    if not result.endswith("\nEND-SEARCH\n"):
        raise Refused("the host search reply was incomplete")
    result = result.removesuffix("END-SEARCH\n")
    checks = re.match(rf"failed on the page host: ({CHECK}(?:, {CHECK})*)", held["why"])[1]
    result += f"run\t{run}\n"
    result += "checks\t" + checks.replace(", ", "\t") + "\n"
    Selection.read(result)
    return result


def prepare(job, mode):
    """Return a checked selection, or print exactly one search result or refusal."""
    try:
        if mode == "search":
            sys.stdout.write(search(job, sys.stdin.read()))
            return 0
        with open(mode, encoding="utf-8") as file:
            selection = Selection.read(file.read())
        inputs(job, selection)
        return selection
    except Refused as e:
        print(f"page held: {e}", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, IndexError, tarfile.TarError):
        print("page held: cannot read the earlier inputs", file=sys.stderr)
    return 1
