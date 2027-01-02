"""Carry finished counts of right answers from the machines that made them to the public repository: fetch, check, commit, push.

counts_home.py --repo CLONE --machines TABLE [--log FILE] [--hold FILE] [--dry-run] [MACHINE ...]

TABLE    one machine a line: a name, a tab, and the folder that holds its finished counts as DATE/FILE.jsonl.
         The folder is HOST:/PATH, read with ssh, or an absolute path on this machine. A star in the path stands for any name.
MACHINE  only these names of the table.
CLONE    a clone for this command alone, with the whole history. Each run that finds counts sets it to the newest origin/main, a dry run too,
         and what lies there besides is lost.
HOLD     one entry a line. A word or a phrase, such as the name of a private machine: no count that says it goes.
         One of up to three letters is compared with the name of the machine alone.
         Or "go DATE/FILE.jsonl ID" for a count that waits because it looks broken, once somebody has read it. The log gives the line to copy.
         In this file and in the table, a # at the start of a line or after a space begins a remark.
LOG      gets one line a machine: what went, what waits for a "go", and what is refused, with the reasons.

A count goes when the code of the newest main accepts it and nothing looks broken. The counts of a machine go in one commit, together with
next/lists/answers.jsonl made anew, in which other files can get another verdict. No published count is changed. One that was taken off main does not
come back, and another count of that file by the same build waits. What the same build has counted goes again only with more questions.
"Sent" in the log means that the commit was seen on main after the push. --dry-run stops before the commit.
The exit code is 0 when every machine had its turn, also when counts wait. It is 1 when one of them did not: the next run tries again.
It is 2 when the command, the clone, the table or the hold file is wrong, and no machine had its turn.
It runs on a Mac or on Linux. git has to be able to push, and ssh to log in, without a question.
"""
import argparse, fcntl, hashlib, io, json, os, re, subprocess, sys, tarfile, time
from datetime import date, timedelta
from pathlib import Path

SUBJECT, TRIES, WAIT = "Record counts of right answers", 5, 900
LIST = "next/lists/answers.jsonl"
THERE, GONE, AGAIN = "published already", "taken off main since they were published", "of a file that the same build has counted"
GO = "To let it go"
IN_A_ROW = 12       # questions in a row without an answer. In the 148 counts that were public on 2 January 2027 it was 6 at most.


def git(repo, *words, check=True):
    """What git says. Without check, the finished process: one that was cut off after WAIT seconds has the code None."""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")} | {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    try: done = subprocess.run(["git", "-C", str(repo), *words], capture_output=True, text=True, errors="replace", env=env, stdin=subprocess.DEVNULL, timeout=WAIT)
    except subprocess.TimeoutExpired: done = subprocess.CompletedProcess(words, None, "", f"no end in {WAIT} seconds")
    if not check: return done
    if done.returncode != 0: raise RuntimeError(f"git {next(w for w in words if w[0] != '-' and '=' not in w)}: {flat(done.stderr or done.stdout)}")
    return done.stdout.strip()


def flat(said):
    return " / ".join(said.split("\n"))[-400:].strip(" /") or "it gave no reason"


def blob(data):
    """The name that git gives to these bytes."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def offered(where, repo):
    """{DATE/FILE.jsonl: its bytes} of one machine, without bytes where two of its folders differ."""
    host, colon, folder = where.partition(":")
    if re.search(r"[^\w./~*+-]", folder if colon else where) or host.startswith("-"): raise RuntimeError("unusual characters in the folder's name")
    if not colon and not (where.startswith("/") and not f"{where}/".startswith(f"{repo}/")): raise RuntimeError("a folder of this machine needs its whole path, outside the clone")
    folder = folder if colon else where
    # Where find fails, tar gets the name of a file that is not there, and fails too. COPYFILE_DISABLE: the tar of a Mac would add a ._FILE for the attributes of each file.
    look = f'export COPYFILE_DISABLE=1; n=0; for d in {folder}; do [ ! -d "$d" ] || n=1; done; [ $n = 1 ] || {{ echo "its folder is not there" >&2; exit 1; }}; for d in {folder}; do ' \
           f'[ ! -d "$d" ] || find "$d" -mindepth 2 -maxdepth 2 -type f -name "*.jsonl" -print0 || printf "/find-failed\\0"; done | tar cPf - --null -T -'
    done = subprocess.run(["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", host, look] if colon else ["sh", "-c", look], capture_output=True, stdin=subprocess.DEVNULL, timeout=300)
    if done.returncode: raise RuntimeError(flat(done.stderr.decode(errors="replace")))
    files = {}
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as tar:
        for member in tar:
            name, data = "/".join(Path(member.name).parts[-2:]), tar.extractfile(member).read()
            if files.setdefault(name, data) != data: files[name] = None
    return files


class Checks:
    """The checks, by the code of the clone as it stands at the newest main."""
    def __init__(self, repo, held):
        sys.path[:0] = [str(repo), str(repo / "scripts")]
        sys.dont_write_bytecode = True
        import right_answers, school_maths
        from next import read_lists
        self.maths, self.answers, self.repo = school_maths, right_answers, repo
        self.known, self.names = school_maths.known_files(repo), school_maths.known_names(repo)
        private = [w for line in (repo / "devices/unpublished.tsv").read_text(encoding="utf-8").splitlines()[1:] for w in line.split("\t") if w]
        self.machines = {w.casefold() for w in [*private, *held]}
        self.words = [w.casefold() for w in [*private, *held] if len(w) > 3 and not w.startswith("go ")]
        self.free = [w.split()[1:] for w in held if w.startswith("go ")]
        self.file = {}
        for f in read_lists.read(repo / "next/lists")["files"].values():
            for mark in (f["mark"], *(f.get("also") or ())): self.file.setdefault(mark, f)
        self.public = [entry["record"] for group in right_answers.counted(repo, refresh=True).values() for entry in group]
        self.blobs = {line.split()[2] for line in git(repo, "ls-tree", "-r", "HEAD", "results/school-maths/").splitlines()}
        raw = git(repo, "log", "--format=", "--raw", "--no-abbrev", "--no-renames", "--full-history", "-m", "HEAD", "--", "results/school-maths/").splitlines()
        self.gone = {name: self.old(git(repo, "cat-file", "blob", name)) for name in {line.split()[3] for line in raw} - self.blobs - {"0" * 40}}

    @staticmethod
    def old(said):
        """The count that a file which is gone held, or None."""
        try: count = json.loads(said)
        except ValueError: return None
        return count if isinstance(count, dict) and all(isinstance(count.get(k), str) for k in ("sha256", "runtime", "right")) else None

    def content(self, count):
        """One name for all marks of an MLX file, whose counts the list shares as well."""
        mark = "sha256:" + count["sha256"]
        return self.file.get(mark, {}).get("mark", mark) if count["runtime"] == "mlx-swift" else mark

    def look(self, name, data):
        """"" for a count that may go, THERE, GONE or AGAIN for one that need not, or why it does not."""
        if data is None: return "two folders of this machine hold different counts of this name"
        if blob(data) in self.blobs: return THERE
        if blob(data) in self.gone: return GONE
        if not self.maths.COUNT_PATH.fullmatch(name): return "its path is not DATE/FILE.jsonl as the repository names its counts"
        if not data.endswith(b"\n"): return "it has no end of line: it may not be whole"
        try: count = self.maths.checked(data, self.known)
        except (ValueError, KeyError, TypeError, RecursionError) as e: return f"the repository does not accept it: {e}"
        day, file = name.split("/")
        if count["date"] != day: return f"it says it is of {count['date']}, and its folder {day}"
        if date.fromisoformat(day) > date.today() + timedelta(1): return "its day has not come yet"
        if not self.maths.named_for(count, file) or count["ref"] not in self.names: return "its name or its model is not one that the repository knows"
        text = (name + json.dumps(count, ensure_ascii=False)).casefold()
        if str(count.get("machine")).casefold() in self.machines or any(w in text for w in self.words): return "it says something that is not public"
        same = lambda c: self.content(c) == self.content(count) and all(c.get(k) == count.get(k) for k in ("runtime", "engine", "backend")) and len(c["right"]) >= len(count["right"])
        if any(map(same, self.public)): return AGAIN
        if (self.repo / "results/school-maths" / name).exists(): return "another count has its name"
        why = "another count of this file by this build was taken off main" if any(same(c) for c in self.gone.values() if c) else self.odd(count)
        if why and [name, blob(data)[:12]] not in self.free: return f"{why}. {GO}: go {name} {blob(data)[:12]}"
        self.public.append(count)       # so that a second one of this file does not go in the same commit
        return ""

    def odd(self, count):
        """What looks like a broken run, and not like a weak model."""
        cut, longest, row = set(count["cut_replies"]), 0, 0
        none = [not said or i in cut for i, said in enumerate(count["said"])]
        for one in none: row = row + 1 if one else 0; longest = max(longest, row)
        if longest > IN_A_ROW: return f"{longest} questions in a row have no answer in time or none at all"
        if sum(none) > .4 * len(none): return f"{sum(none)} of {len(none)} questions have no answer in time or none at all"
        model = self.file.get("sha256:" + count["sha256"], {}).get("model")
        others = [c for c in self.public if self.content(c) == self.content(count) or model and self.file.get("sha256:" + c["sha256"], {}).get("model") == model]
        gaps = [self.answers.gap(count["right"], c["right"]) for c in others if self.answers.comparable(count, c)]
        if gaps and all(one < two and p < 1e-9 for one, two, p, _ in gaps): return f"{count['right'].count('1')} right is far below each of the {len(gaps)} other counts of its file and its model"
        return ""


def newest(repo):
    """The clone at the newest main -> its commit."""
    for left in (Path(git(repo, "rev-parse", "--absolute-git-dir")) / name for name in ("index.lock", "HEAD.lock")):    # from a git that was stopped half-way: this command is the only one here
        if left.exists() and time.time() - left.stat().st_mtime > 3600: left.unlink()
    git(repo, "fetch", "-q", "--no-tags", "origin", "refs/heads/main"); git(repo, "checkout", "-q", "--force", "--detach", "FETCH_HEAD"); git(repo, "clean", "-q", "-fdx", "results/school-maths", "next/lists")
    return git(repo, "rev-parse", "HEAD")


def verdicts(repo, but=()):
    """{file: (not fewer right than the MLX file it is held against, no comparison yet)}, without the files that these counts are of."""
    return {x["mark"]: (x["ok"], bool(x.get("uncompared"))) for x in map(json.loads, (repo / LIST).read_text(encoding="utf-8").splitlines()) if x.get("count") not in but}


def commit(repo, files):
    """The commit, and how many other files of the list have another verdict with the new counts."""
    paths, before = [f"results/school-maths/{name}" for name in files], verdicts(repo)
    for path, data in zip(paths, files.values()): (repo / path).parent.mkdir(parents=True, exist_ok=True); (repo / path).write_bytes(data)
    done = subprocess.run([sys.executable, "-B", "next/answers_list.py"], cwd=repo, capture_output=True, text=True, errors="replace", timeout=WAIT)
    if done.returncode: raise RuntimeError(f"the list could not be made: {flat(done.stderr or done.stdout)}")
    git(repo, "add", "--", LIST, *paths); name, email = git(repo, "log", "-1", "--format=%an%n%ae", "--", LIST).splitlines()
    git(repo, "-c", f"user.name={name}", "-c", f"user.email={email}", "commit", "-q", "-m", SUBJECT)
    return git(repo, "rev-parse", "HEAD"), sum(before.get(mark, now) != now for mark, now in verdicts(repo, paths).items())


def look(repo, held, files):
    """{name: what Checks.look says}, from a process of its own: each run has to load the code of the newest main."""
    asked = json.dumps(dict(held=held, files={n: None if d is None else d.decode("utf-8", "surrogateescape") for n, d in files.items()}))
    done = subprocess.run([sys.executable, "-B", __file__, "--repo", str(repo), "--look"], input=asked, capture_output=True, text=True, errors="replace", timeout=WAIT)
    if done.returncode: raise RuntimeError(f"the checks did not run: {flat(done.stderr)}")
    return json.loads(done.stdout.splitlines()[-1])


def carry(repo, where, held, dry=False):
    """Returns whether the machine had its turn, and the words for the log."""
    files = offered(where, repo)
    if not files: return True, "no finished count is there"
    for _ in range(TRIES):
        base = newest(repo); why = look(repo, held, files); go = {n: files[n] for n, w in why.items() if not w}
        rest = "".join(f"; {n} {word}" for word in (THERE, GONE, AGAIN) if (n := sum(w == word for w in why.values()))) + "".join(f"; {'waits' if GO in w else 'refused'}: {n} ({w})" for n, w in why.items() if w not in ("", THERE, GONE, AGAIN))
        if dry or not go: return True, f"{'would send' if dry else 'sent'} {len(go)}{''.join(' ' + n for n in go)}{rest}"
        sha, turned = commit(repo, go); push = git(repo, "push", "-q", "origin", "HEAD:refs/heads/main", check=False)
        # What the push says does not count: it may have been cut off after it arrived. Main tells.
        try: git(repo, "fetch", "-q", "--no-tags", "origin", "refs/heads/main"); main = git(repo, "rev-parse", "FETCH_HEAD")
        except RuntimeError as e: return False, f"not known whether {sha[:9]} arrived ({e}): {' '.join(go)}{rest}"
        if git(repo, "merge-base", "--is-ancestor", sha, main, check=False).returncode == 0:
            return True, f"sent {len(go)} as {sha[:9]}:{''.join(' ' + n for n in go)}{f'; {turned} other files have another verdict now' if turned else ''}{rest}"
        if push.returncode is None and main == base: return False, f"not known whether {sha[:9]} will arrive ({push.stderr}): {' '.join(go)}{rest}"
        if main == base: return False, f"main did not take the commit: {flat(push.stderr)}{rest}"
    return False, f"main moved {TRIES} times while the counts were on their way{rest}"


def lines(path):
    """What the lines say without the remarks, which begin with a #."""
    return [l for l in (re.split(r"(?:^|\s)#", line)[0].strip() for line in path.read_text(encoding="utf-8").splitlines()) if l]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", type=lambda s: Path(s).expanduser().resolve(), required=True)
    for name in ("--machines", "--log", "--hold"): p.add_argument(name, type=lambda s: Path(s).expanduser())
    p.add_argument("--dry-run", action="store_true"); p.add_argument("--look", action="store_true", help=argparse.SUPPRESS); p.add_argument("machine", nargs="*")
    args = p.parse_args()
    if args.look:
        asked = json.load(sys.stdin); checks = Checks(args.repo, asked["held"])
        print(json.dumps({n: checks.look(n, None if d is None else d.encode("utf-8", "surrogateescape")) for n, d in sorted(asked["files"].items())})); return 0
    if not args.machines: p.error("--machines is missing")
    try: table, held = [re.split(r"\t+", l, maxsplit=1) for l in lines(args.machines)], lines(args.hold) if args.hold else []
    except (OSError, UnicodeError) as e: p.error(f"the table or the hold file cannot be read: {e}")
    if Path(git(args.repo, "rev-parse", "--show-toplevel")).resolve() != args.repo: p.error(f"{args.repo} is not the top of a clone")
    if git(args.repo, "rev-parse", "--is-shallow-repository") == "true": p.error("the clone lacks the history, which tells what was taken off main")
    if wrong := [l for l in table if len(l) != 2 or sum(l[0] == other[0] for other in table) > 1]: p.error(f"each machine needs one line, with a tab before its folder: {wrong[0][0]}")
    if wrong := set(args.machine) - {name for name, _ in table} or not table: p.error(f"not in the table: {' '.join(sorted(wrong)) if table else 'it is empty'}")
    if wrong := [l for l in held if l.startswith("go ") and len(l.split()) != 3]: p.error(f'this is no "go DATE/FILE.jsonl ID": {wrong[0]}')
    log = args.log.open("a", encoding="utf-8") if args.log else None
    def say(words):
        line = time.strftime("%m-%d %H:%M:%S") + "\tcounts " + words; print(line, flush=True)
        if log: print(line, file=log, flush=True)
    with open(Path(git(args.repo, "rev-parse", "--absolute-git-dir")) / "counts-lock", "w") as lock:
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: say("another run is at work"); return 1
        through = True
        for name, where in table:
            if args.machine and name not in args.machine: continue
            try: good, words = carry(args.repo, where.strip(), held, args.dry_run)
            except Exception as e: good, words = False, f"stopped: {flat(str(e)) if isinstance(e, RuntimeError) else f'{type(e).__name__}, {flat(str(e))}'}"     # the next machine still has its turn
            say(f"{name}: {words}"); through = through and good
    return 0 if through else 1


if __name__ == "__main__": sys.exit(main())
