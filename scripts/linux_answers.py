"""Count missing answers after a Linux measurement or on a free morning, as ./bench answers --missing does.

Replies and the history of failures stay in ~/bench-linux/answers on the host, across weeks and code folders.
A refused count can drop a long run of empty replies after a good start.
Each queue row has its own output beside the week's folder. Only checked counts and the manifest travel home.
A model file that a count fetched is removed when the count is whole or given up. The measurement keeps its own copies.
"""
import glob
import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import time

STARTED = time.monotonic()

import answers
import compare
import school_maths as maths

MANIFEST = "MANIFEST.json"


def traces(path):
    """A fetched model file, the weight cache that its engine wrote beside it, and the part of a download that was killed. A link is not
    ours: the Hub's own tools make it, to a content that others may use."""
    path = Path(path)
    name = glob.escape(path.name)
    beside = (*path.parent.glob(name + "_*.xnnpack_cache"), *path.parent.glob(f".{name}.*"))
    return [p for p in (path, *beside) if p.is_file() and not p.is_symlink()]


class History:
    """Remember repeated failures of one model file with one program, and the model files that counts fetched. A time limit is ordinary
    progress, and so is a failure after new replies."""

    def __init__(self, work):
        self.path = work / "failures.json"
        self.notes = []
        try:
            self.failures = dict(json.loads(self.path.read_bytes())) if self.path.exists() else {}
        except (ValueError, TypeError):
            self.failures = {}
            self.notes.append("The list of failures was unreadable. It starts again.")
        self.fetched_path = work / "fetched.json"
        try:
            self.fetched = dict(json.loads(self.fetched_path.read_bytes())) if self.fetched_path.exists() else {}
        except (ValueError, TypeError):
            self.fetched = {}
            self.notes.append("The list of fetched model files was unreadable. Some may stay on the disk.")
        self.version = [maths.answer_check.sha256(Path(m.__file__)) for m in (answers, maths, maths.gsm8k_answer, maths.answer_check)]

    def key(self, file):
        return file["runtime"] + "/" + file["sha256"]

    @staticmethod
    def write(path, data):
        from run_linux_week import write_json
        write_json(path, data)

    def attempts(self, file, engine):
        key = self.key(file)
        version = [file["ref"], file.get("revision"), engine, *self.version]
        if self.failures.get(key, {}).get("version") != version:
            self.failures[key] = dict(version=version, causes={})
        return self.failures[key]["causes"]

    def expect(self, files):
        """Write down the files before any download, so that a later row can remove them if this one is killed."""
        for key in self.fetched.keys() - {self.key(f) for f in files}:
            self.remove(key)        # this row does not count this file
        for f in files:
            if "source_directory" in f or not f["file"]:
                continue
            key, new = self.key(f), [str(compare.snapshot(f) / name) for name in compare.model_list.shards(f)]
            old = self.fetched.get(key, {}).get("files", [])
            if set(old) - set(new):
                self.remove(key)    # the same content in another place
                if key in self.fetched:     # not removed: the next row tries again, under a name that no file has
                    self.fetched["left " + old[0]] = self.fetched.pop(key)
                old = []
            # One of several parts can be here already. That one was here before.
            self.fetched[key] = dict(repository=str(compare.hub_repo(f)), files=[p for p in new if p in old or not Path(p).exists()])
        self.write(self.fetched_path, self.fetched)

    def settle(self):
        """Forget what this row wrote down and never fetched. If such a file comes later, somebody else fetched it."""
        for key in [key for key, mark in self.fetched.items() if not any(map(traces, mark["files"]))]:
            self.remove(key)

    def remove(self, key):
        """Kept, the files of many weeks would fill the disk that the measurement needs too."""
        mark = self.fetched.get(key)
        if not mark:
            return
        try:
            for path in map(Path, mark["files"]):
                for trace in traces(path):
                    trace.unlink(missing_ok=True)
                for folder in path.parents:
                    if not folder.is_relative_to(mark["repository"]):
                        break
                    if folder.is_dir():
                        if any(folder.iterdir()):
                            break
                        folder.rmdir()
            del self.fetched[key]
            self.write(self.fetched_path, self.fetched)
        except OSError as exc:      # the count is worth more than the room, and the next row tries again
            note = f"{Path([*mark['files'], key][0]).name} could not be removed ({type(exc).__name__})."
            if note not in self.notes:
                self.notes.append(note)

    def blocked(self, file, engine):
        given_up = any(n >= 3 for n in self.attempts(file, engine).values())
        if given_up:                # and the row that gave it up may have been killed before it removed the file
            self.remove(self.key(file))
        return given_up

    def failed(self, file, engine, exc):
        causes = self.attempts(file, engine)
        # On a busy computer one slow reply can end a count. While its replies grow, the file is not given up.
        seen = self.failures[self.key(file)]
        replies = sum(p.read_bytes().count(b"\n") for p in (maths.progress_path(file, self.path.parent, n) for n in (1, maths.TOGETHER)) if p.exists())
        if seen.get("replies") != replies:
            causes.clear()
            seen["replies"] = replies
        # A diagnostic can quote a reply. Only the kind of error and the file name go home.
        kind = type(exc).__name__
        cause = hashlib.sha256(f"{kind} {exc}".encode()).hexdigest()
        n = causes[cause] = causes.get(cause, 0) + 1
        self.write(self.path, self.failures)
        if n <= 3:
            note = f"{file['ref']} failed ({kind})"
            if n == 3:
                note += " three times for the same cause. Skipping until the file or program changes."
                self.remove(self.key(file))
            self.notes.append(note)

    def completed(self, file):
        self.failures.pop(self.key(file), None)
        self.write(self.path, self.failures)
        self.remove(self.key(file))


def guard(folder, deadline):
    """The count and its engines get their own process group. Even if the queue kills only the parent, the engines end too."""
    parent = os.getpid()
    if os.getpgrp() != parent:
        os.setpgid(0, 0)
    if os.fork():
        return
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        while os.getppid() == parent and not (folder / "stop").exists():
            left = deadline - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(left, 0.5))
    finally:
        os.killpg(parent, signal.SIGKILL)


def deadlines(start, hours, until=None):
    """When the guard stops the group and when to stop asking questions."""
    end = start + hours * 3600
    if until is not None:
        end = min(end, time.monotonic() + (until - time.time()))
    return end, end - min(900, (end - start) / 2)


def count(folder, options, deadline=None):
    import run_linux_week as week
    work = folder.parent.parent / "answers"
    work.mkdir(parents=True, exist_ok=True)
    args = answers.arguments(["--missing", "--out", str(work), *options])
    if deadline is None:
        _, deadline = deadlines(time.monotonic(), args.hours)
    history = History(work)
    folder.mkdir(parents=True, exist_ok=True)
    args.results = folder
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        # Use the summary for earlier weeks and include the speeds that just ran.
        results = Path(temp) / "results"
        (results / "raw").mkdir(parents=True)
        campaign = folder.name.removesuffix("-answers")
        if campaign.endswith("-linux"):
            (results / "raw" / campaign).symlink_to(folder.with_name(campaign))
        (results / "summary").symlink_to(maths.ROOT / "results/summary")
        files, missing = answers.missing(answers.page_lines(results), answers.model_list.load()["models"])
        ready = list(answers.plan(files, args))
        history.expect(ready)
        if ready:
            answers.run(ready, args, deadline, Path(temp), history)
        else:
            history.notes.append("No missing count can run here within the limits." if missing else "No counts missing.")
        history.settle()
    files = {str(p.relative_to(folder)): week.sha256(p) for p in folder.glob("*/*.jsonl")}
    week.write_json(folder / week.MANIFEST, dict(campaign=folder.name, files=files, notes=history.notes))


def export(folder):
    """Check before sending too. Never archive a directory that might contain private files."""
    if not (folder / MANIFEST).is_file():
        return None
    manifest = json.loads((folder / MANIFEST).read_bytes())
    known = maths.known_files(maths.ROOT) if manifest["files"] else set()
    records = {}
    for name in manifest["files"]:
        path = folder / name
        try:
            if not maths.COUNT_PATH.fullmatch(name) or path.resolve() != path:
                raise ValueError("outside the count folder")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != manifest["files"][name]:
                continue
            maths.checked(data, known)
            records[name] = data.decode()
        except (OSError, ValueError, TypeError):
            pass  # The manifest still names the file, so the ledger will too.
    return dict(campaign=manifest["campaign"], files=manifest["files"], notes=manifest["notes"], records=records)


if __name__ == "__main__":
    import run_linux_week as week  # only the Linux command needs the measurement runner
    target = Path(sys.argv[1]).absolute()
    if sys.argv[2] == "--read":
        print(json.dumps(export(target)))
    else:
        options, until = sys.argv[2:], None
        if options[0] == "--until":
            until, options = int(options[1]), options[2:]
        end, deadline = deadlines(STARTED, float(options[options.index("--hours") + 1]), until)
        if end <= time.monotonic() or (target / "stop").exists():
            sys.exit(0)
        guard(target, end)
        # Only another count shares these work files. The queue keeps measurements separate.
        with week.alone(target.name, target.parent.parent / "answers.lock"):
            if not (target / MANIFEST).exists():
                count(target, options, deadline)
