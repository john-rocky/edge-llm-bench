"""Count missing answers after a Linux measurement, using the same plan as ./bench answers --missing.

Replies and the history of failures stay in ~/bench-linux/answers on the host, across weeks and code folders.
Only deleting a .work file by hand or starting again with changed settings removes those replies.
Each queue row has its own output beside the week's folder. Only checked counts and the manifest travel home.
"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

import answers
import run_linux_week as week
import school_maths as maths


class History:
    """Remember repeated failures of one model file with one program. A time limit is ordinary progress."""

    def __init__(self, work):
        self.path = work / "failures.json"
        self.failures = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.notes = []
        self.version = [week.sha256(Path(m.__file__)) for m in (answers, maths, maths.gsm8k_answer, maths.answer_check)]

    def key(self, file):
        return file["runtime"] + "/" + file["sha256"]

    def attempts(self, file, engine):
        key = self.key(file)
        version = [file["ref"], file.get("revision"), engine, *self.version]
        if self.failures.get(key, {}).get("version") != version:
            self.failures[key] = dict(version=version, causes={})
        return self.failures[key]["causes"]

    def blocked(self, file, engine):
        return any(n >= 3 for n in self.attempts(file, engine).values())

    def failed(self, file, engine, exc):
        causes = self.attempts(file, engine)
        # A diagnostic can quote a reply. Only the kind of error and the file name go home.
        kind = type(exc).__name__
        cause = hashlib.sha256(f"{kind} {exc}".encode()).hexdigest()
        n = causes[cause] = causes.get(cause, 0) + 1
        week.write_json(self.path, self.failures)
        if n <= 3:
            note = f"{file['ref']} failed ({kind})"
            if n == 3:
                note += " three times for the same cause. Skipping until the file or program changes."
            self.notes.append(note)

    def completed(self, file):
        self.failures.pop(self.key(file), None)
        week.write_json(self.path, self.failures)


def count(folder, options):
    work = folder.parent.parent / "answers"
    work.mkdir(parents=True, exist_ok=True)
    args = answers.arguments(["--missing", "--out", str(work), *options])
    deadline = time.monotonic() + args.hours * 3600
    history = History(work)
    folder.mkdir(parents=True, exist_ok=True)
    args.results = folder
    with tempfile.TemporaryDirectory() as temp:
        # Use the summary for earlier weeks and include the speeds that just ran.
        results = Path(temp) / "results"
        (results / "raw").mkdir(parents=True)
        campaign = folder.name.removesuffix("-answers")
        (results / "raw" / campaign).symlink_to(folder.with_name(campaign))
        (results / "summary").symlink_to(maths.ROOT / "results/summary")
        files, missing = answers.missing(answers.page_lines(results), answers.model_list.load()["models"])
        ready = list(answers.plan(files, args))
        if ready:
            answers.run(ready, args, deadline, Path(temp), history)
        else:
            history.notes.append("No missing count can run here within the limits." if missing else "No counts missing.")
    files = {str(p.relative_to(folder)): week.sha256(p) for p in folder.glob("*/*.jsonl")}
    week.write_json(folder / week.MANIFEST, dict(campaign=folder.name, files=files, notes=history.notes))


def export(folder):
    """Check before sending too. Never archive a directory that might contain private files."""
    if not (folder / week.MANIFEST).is_file():
        return None
    manifest = json.loads((folder / week.MANIFEST).read_text())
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
    target = Path(sys.argv[1]).absolute()
    if sys.argv[2] == "--read":
        print(json.dumps(export(target)))
    else:
        # Only another count shares these work files. The queue keeps measurements separate.
        with week.alone(target.name, target.parent.parent / "answers.lock"):
            if not (target / week.MANIFEST).exists():
                count(target, sys.argv[2:])
