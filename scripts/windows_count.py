"""On the dashboard clock, collect PC counts and give the PC a free window."""
import argparse
import contextlib
import datetime
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.request

import windows_week as week
from windows_week import dj, ex, ROOT
import school_maths as maths

sys.path.insert(0, str(ROOT))
from next import answers_list, read_lists, to_count

KEY = "winpc"
SCHEDULE = ROOT / "ops/dashboard-v1/schedule.json"
VIEW_URL = "https://john-rocky.github.io/edge-llm-bench/view.json"


def scripts(facts):
    kit = facts.get("answers", {}).get("kit") or ex.root() + r"\answers-kit"
    return kit.rstrip("\\/") + r"\scripts"


def remote(option, facts):
    def quote(word):
        return "'" + word.replace("'", "''") + "'"

    root = ex.root()
    python = facts.get("answers", {}).get("python", "python")
    script = scripts(facts) + r"\windows_answers.py"
    work = root + r"\answers"
    if option == "--read":
        # A collection has no live signal from the clock. Only a monitored run may rebuild.
        option += " --no-repair"
        for key in ("busy_file", "active_dir"):
            if facts.get(key):
                option += " --" + key.replace("_", "-") + " " + quote(facts[key])
    return f"& {quote(python)} -B -X utf8 {quote(script)} {quote(work)} {option}; exit $LASTEXITCODE"


def read(facts):
    if held(facts):
        return {"stopped": "PC in use"}
    report = json.loads(ex.ssh(remote("--read", facts), timeout=120).stdout)
    return {"stopped": "PC in use"} if held(facts) else report


def held(facts):
    paths = [Path(dj.LOG_DIR) / (KEY + "-week.json")]
    if facts.get("hold"):
        paths.append(Path(facts["hold"]).expanduser())
    for path in paths:
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return True
        return True
    return False


def page(facts):
    name = facts.get("answers", {}).get("view")
    path = Path(name).expanduser() if name else Path(dj.LOG_DIR) / "view.json"
    if not name and (not path.is_file() or time.time() - path.stat().st_mtime > 20 * 3600):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with maths.atomic_write(path, "w+b") as part:
                with urllib.request.urlopen(VIEW_URL, timeout=60) as source:
                    shutil.copyfileobj(source, part)
                part.seek(0)
                view = json.loads(part.read().decode("utf-8"), object_pairs_hook=to_count.make.unique_object)
                to_count.check_view(view)
        except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            pass  # The last good copy still has to meet the age limit below.
    if not path.is_file():
        raise ValueError("missing view.json")
    if time.time() - path.stat().st_mtime > 8 * 86400:
        raise ValueError("view.json older than eight days")
    return path


def in_use(facts, now, until, owner=None, check_commands=True):
    """The PC checks its own markers. Check local holds even between command checks."""
    if not any(facts.get(k) for k in ("booked", "in_use", "busy_file", "active_dir")):
        return True
    try:
        if held(facts) or dj.device_lock_holder(KEY):
            return True
        if not check_commands:
            return False
        for key, args, timeout in (("booked", [f"{now:%FT%H:%M}", f"{until:%FT%H:%M}"], 60), ("in_use", [], 30)):
            command = facts.get(key)
            if not command:
                continue
            if not isinstance(command, list):
                return True
            rc, out = dj.sh([*map(os.path.expanduser, command), *args], timeout=timeout)
            if key == "booked" and rc == 1 and owner and out.strip() == owner:
                continue
            if rc:
                return True
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return True
    return False


@contextlib.contextmanager
def booking(facts, job):
    command = facts.get("book")
    if not command:
        yield None
        return
    if not isinstance(command, list):
        raise ValueError("invalid book command")
    command = list(map(os.path.expanduser, command))
    hours = [datetime.datetime.fromtimestamp(job[k]).strftime("%FT%H:%M") for k in ("start", "until")]
    owner = f"windows-count-{time.time_ns()}"
    if dj.sh([*command, "booked", *hours, owner], timeout=60)[0]:
        raise RuntimeError("could not book the PC")
    try:
        yield owner
    finally:
        if dj.sh([*command, "free", *hours], timeout=60)[0]:
            raise RuntimeError("could not free the PC")


def automatic(path):
    try:
        return week.read_json(path)["devices"][KEY]["answers"]["auto"] is True
    except (KeyError, TypeError):
        return False


def launch(facts, job, schedule=None):
    """Stop renewing the lease as soon as the PC is in use."""
    cmd = ["ssh", *ex.LINK, "-o", "BatchMode=yes", ex.host(), remote("--clock", facts)]
    until = datetime.datetime.fromtimestamp(job["until"]).astimezone()
    with booking(facts, job) as owner, subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as pc:
        try:
            try:
                pc.stdin.write(json.dumps(job).encode() + b"\n")
                next_check = 0
                while pc.poll() is None and time.time() < job["until"]:
                    tick = time.monotonic()
                    due = tick >= next_check
                    if due:
                        next_check = tick + 30
                        if schedule is not None and not automatic(schedule):
                            break
                    if in_use(facts, datetime.datetime.now().astimezone(), until, owner, check_commands=due):
                        break
                    pc.stdin.write(f"{time.time()}\n".encode())
                    pc.stdin.flush()
                    time.sleep(2)
                pc.stdin.close()
            except BrokenPipeError:
                # The worker may already have sent its last line.
                pass
            pc.stdin = None
            out, _ = pc.communicate(timeout=20)
            if pc.returncode:
                raise ConnectionError
            return json.loads(out)
        finally:
            if pc.poll() is None:
                pc.kill()


def install(name, data, digest, known, names):
    if not maths.COUNT_PATH.fullmatch(name) or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("unexpected path or content")
    r = maths.checked(data, known)
    path = maths.RESULTS / name
    system = "Linux x86_64" if r["runtime"] == "mlx-swift" else "Windows"
    if (r["date"] != path.parent.name or not maths.named_for(r, path.name) or r["ref"] not in names
            or r["backend"] != "gpu" or r["on"] != system or path.resolve() != path or path.is_symlink()):
        raise ValueError("wrong date, computer or name")
    fresh = not path.exists()
    if not fresh:
        if path.read_bytes() != data:
            raise ValueError("name already in use")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        with maths.atomic_write(path, "wb") as stream:
            stream.write(data)
    return r, fresh


def committed(rel, digest):
    # A previous call may have ended between the commit and the receipt.
    result = subprocess.run(["git", "show", "HEAD:" + rel], cwd=ROOT, capture_output=True)
    return result.returncode == 0 and hashlib.sha256(result.stdout).hexdigest() == digest


class Collection:
    """Two reads can bring the same record. Check and offer it once per call."""
    def __init__(self, receipt):
        self.receipt = receipt
        self.sent = json.loads(receipt.read_bytes()) if receipt.exists() else {}
        self.seen = set()
        self.got, self.pending = {}, {}
        self.notes = []
        self.completed = self.recovered = self.already = 0
        self.behind = False
        self.read = False
        self.inventory_error = ""

    def take(self, report):
        self.read = True
        if not report:
            return
        if report["campaign"] != "records":
            raise ValueError("wrong manifest")
        self.behind = report.get("behind", False)
        files = [(name, digest) for name, digest in report["files"].items() if (name, digest) not in self.seen]
        if not files:
            return
        known, names = maths.known_files(ROOT), maths.known_names(ROOT)
        for name, digest in files:
            self.seen.add((name, digest))
            rel = "results/school-maths/" + name
            try:
                data = report["records"][name].encode()
                record, fresh = install(name, data, digest, known, names)
                if self.sent.get(rel) == digest or committed(rel, digest):
                    continue
                if fresh:
                    self.got[name] = dict(record, path=rel)
                self.pending[rel] = digest
            except (ValueError, KeyError, TypeError, OSError, AttributeError):
                self.notes.append("1 waiting (record refused)")
        if self.got:
            answers_list.right_answers.counted.cache_clear()

    def reasons(self, report, prior=False):
        for note in report["notes"]:
            if (re.fullmatch(r"[0-9]+ waiting \([\w .,:()/-]+\)", note)
                    or note in ("A download could not be removed.", "A download could not be removed (file busy).")):
                self.notes.append(("previous run reported " if prior else "") + note)

    def post(self, allowed):
        if not self.pending:
            return
        if not allowed:
            print("Would post", *self.pending)
            self.notes.append("posting off")
            return
        subprocess.run([sys.executable, "scripts/dashboard_post.py", "--answers", *self.pending],
                       cwd=ROOT, check=True)
        maths.write(self.receipt, {**self.sent, **self.pending})
        self.pending.clear()

    def summary(self):
        parts = [f"{self.completed} counted this call", f"{self.recovered} recovered"]
        if self.already:
            parts.append(f"{self.already} already counted")
        records = {"sha256:" + r["sha256"]: {"path": None, **r} for r in self.got.values()}
        verdicts = {line["mark"]: line for line in answers_list.verdicts(records=records)} if records else {}
        for mark, record in records.items():
            line = verdicts.get(mark, {})
            verdict = "failed" if line.get("ok") is False else "uncompared" if not line or line.get("uncompared") else "passed"
            parts.append(f"{record['ref']} {verdict} {record['right'].count('1')}/{len(record['right'])}")
        if self.completed + self.recovered > len(self.got):
            parts.append(f"{self.completed + self.recovered - len(self.got)} still on PC")
        if self.behind:
            parts.append("manifest repair deferred")
        if self.inventory_error:
            parts.append(f"inventory failed ({self.inventory_error})")
        parts.append(f"{len(self.pending)} waiting for posting (collected records only)" if self.read
                     else "posting queue not checked")
        return ", ".join(parts + self.notes)


def window(schedule, settings, facts, files):
    now = datetime.datetime.now().astimezone()
    until = now + datetime.timedelta(hours=settings["hours"])
    slot = dj.next_firing(dj.slot_times(schedule, KEY) + dj.release_mornings(schedule, KEY), now)
    if slot:
        until = min(until, slot - datetime.timedelta(minutes=1))
    if until <= now:
        return None
    # Somebody's booking later in these hours leaves the first half or quarter.
    ends = [until] + [now + (until - now) / n for n in (2, 4) if (until - now) / n >= datetime.timedelta(minutes=30)]
    until = next((end for end in ends if not in_use(facts, now, end)), None)
    if until is None:
        return None
    private = facts.get("answers", {})
    return dict(start=now.timestamp(), until=until.timestamp(), files=files, settings=settings,
                answers={k: private[k] for k in ("python", "env", "wsl_python", "wsl_env") if k in private},
                **{k: facts[k] for k in ("busy_file", "active_dir", "wsl_distro") if facts.get(k)})


def visit(schedule, settings, start, post, counts, auto, schedule_path=SCHEDULE):
    facts = week.host_facts(KEY)
    os.environ.update(BENCH_WINDOWS_SSH_HOST=facts["ssh"], BENCH_WINDOWS_ROOT=facts["root"])
    if start:
        try:
            view = page(facts)
        except (ValueError, OSError) as exc:
            counts.inventory_error = str(exc) if isinstance(exc, ValueError) else "cannot read view.json"
            if not post:
                return
            start = False
    if held(facts):
        counts.notes.append("PC in use, collection deferred")
        return
    report = read(facts)
    if report and report.get("stopped"):
        counts.notes.append(report["stopped"] + ", collection deferred")
        return
    counts.take(report)
    counts.recovered = len(counts.got)
    if start:
        try:
            files = to_count.inventory(schedule["devices"], view)
            if auto:
                files = [f for f in files if f["runtime"] in settings.get("runtimes", ())]
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            counts.inventory_error = str(exc) or type(exc).__name__
            return
        if not files and not counts.behind:
            counts.notes.append("no files to count")
            return
        job = window(schedule, settings, facts, files)
        if not job:
            counts.notes.append(f"{len(files)} waiting (PC in use)")
            return
        names = ("windows_answers.py", "windows_answer_child.py", "windows_answer_files.py", "school_maths.py")
        want = {name: maths.answer_check.sha256(ROOT / "scripts" / name) for name in names}
        different = ex.host_mismatch(scripts(facts).replace("'", "''"), want)
        if different:
            counts.notes.append(f"PC script SHA-256 mismatch ({', '.join(different)}), count skipped")
            return
        report = launch(facts, job, schedule_path if auto else None)
        counts.completed = report["completed"]
        counts.already = report.get("already", 0)
        counts.reasons(report)
        if report["stopped"] or held(facts):
            counts.notes.append((report["stopped"] or "PC in use") + ", collection deferred")
        else:
            more = read(facts)
            if more and more.get("stopped"):
                counts.notes.append(more["stopped"] + ", collection deferred")
            else:
                counts.take(more)
    elif report:
        counts.reasons(report, prior=True)


def run(schedule, args):
    settings = schedule["devices"][KEY]["answers"]
    post = settings["post"] is True and not args.no_post
    start = not args.collect and not args.no_auto and (args.start or settings["auto"] is True)
    if not (post or start or args.collect):
        print("0 counted, automatic counting and posting are off")
        return 0
    receipt = Path(dj.LOG_DIR) / "windows-counts.json"
    try:
        with maths.count_lock(receipt):
            counts = Collection(receipt)
            code = 0
            try:
                visit(schedule, settings, start, post, counts, auto=start and not args.start,
                      schedule_path=getattr(args, "schedule", SCHEDULE))
            except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, week.End) as exc:
                counts.notes.append(f"collection incomplete ({type(exc).__name__}), retry next call")
                code = 1
            try:
                counts.post(post)
            except (OSError, subprocess.SubprocessError):
                counts.notes.append("post failed, retry next call")
                code = 1
            print(counts.summary())
            return 1 if counts.inventory_error else code
    except maths.AlreadyCounting:
        print("0 counted this call, another count is already running")
        return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--collect", action="store_true", help="read the PC without starting a count")
    mode.add_argument("--start", action="store_true", help="request one window by hand")
    parser.add_argument("--schedule", type=Path, default=SCHEDULE)
    parser.add_argument("--no-auto", action="store_true", help="the firing did not allow a count")
    parser.add_argument("--no-post", action="store_true", help="keep posting off for this call")
    try:
        args = parser.parse_args()
        return run(json.loads(args.schedule.read_bytes()), args)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, week.End) as exc:
        print(f"Count interrupted ({type(exc).__name__}). Read the PC again on the next call.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
