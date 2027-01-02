"""Count the right answers that the public page waits for on this Linux computer, one file after the other until the time is up.

counts_make.py --results DIR --hours N [--max-gb N] [--work DIR] [--view FILE] [--gpu] [--list]

next/to_count.py says which files and in which order, the ones that are measured beside another file first.
--results  a finished count is DIR/DATE/FILE.jsonl. next/tools/counts_home.py carries it from there to the repository.
--hours    when it ends, whatever is running then. It starts no count that does not fit, and goes on with a smaller file.
--work     the replies so far, from which the next run goes on, and what failed. A file that fails three times in the same way, without a new reply,
           is left out until it or its program changes. While a file named stop lies in this folder, nothing is counted.
--view     the page's view.json. Without it the public page is asked, and a copy of up to eight days serves when it does not answer.
--gpu      counts files of MLX on the NVIDIA card. Without it files of llama.cpp and LiteRT-LM are counted on the processor, where MLX would need days.
           Both kinds of run can share --results, at the same time too, but not --work. By itself each takes a folder of its own beside --results.
--list     only says which files wait for a count here.

The pinned programs of llama.cpp and LiteRT-LM are downloaded when this computer lacks them; --gpu needs mlx-lm (docs/right-answers.md), and leaves its files
out without it. It downloads what it counts, and removes what it downloaded once the count is whole or given up. The exit code is 1 when a count failed,
when a program did not come, or when another run is at work.
"""
import argparse, fcntl, json, shutil, subprocess, sys, time
from http.client import HTTPException
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import answers, linux_answers, linux_engines, model_bits
from next import to_count
from next.make import unique_object
from school_maths import atomic_write

PAGE = "https://john-rocky.github.io/edge-llm-bench/view.json"


def good(data):
    """A page that has rows and every field that the choice needs."""
    view = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object); to_count.check_view(view)
    if not view["rows"]: raise ValueError("it has no rows")
    return data


def page(work, url=PAGE):
    """The public page's numbers, or the last good copy."""
    path = work / "view.json"
    try:
        with urllib.request.urlopen(url, timeout=60) as answer: data = good(answer.read())
        with atomic_write(path, "wb") as out: out.write(data)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError) as e:
        if not path.is_file() or time.time() - path.stat().st_mtime > 8 * 86400: raise ValueError(f"the page gives no usable view.json: {e}") from e
        print(f"The page gives no usable view.json ({e}). The last copy is used.", flush=True)
    return path


def finished(results):
    """The contents that have a count here already."""
    found = set()
    for path in results.glob("*/*.jsonl"):
        try: found.add(json.loads(path.read_text(encoding="utf-8"))["sha256"])
        except (OSError, ValueError, KeyError, TypeError) as e: print(f"{path}: no count ({type(e).__name__})", flush=True)
    return found


def due(view, results, max_gb, gpu=False):
    """The files that this computer can ask, in the order of next/to_count.py."""
    done = finished(results)
    return [f for f in to_count.inventory({"linux-cpu": {"answers": {"max_gb": max_gb}}}, view)
            if "linux-cpu" in f["systems"] and f["runtime"] in (("mlx-swift",) if gpu else ("llama.cpp", "litert-lm")) and f["sha256"] not in done]


class History(linux_answers.History):
    """What failed and what was downloaded, as scripts/linux_answers.py keeps it, and how often a run was killed while it asked a file."""
    def __init__(self, work):
        super().__init__(work); self.killed_path = work / "killed.json"; self.asking = None
        try: self.killed = {key: int(n) for key, n in json.loads(self.killed_path.read_bytes()).items()} if self.killed_path.exists() else {}
        except (ValueError, TypeError, AttributeError): self.killed = {}; self.notes.append("The list of files at which a run was killed was unreadable. It starts again.")

    def last(self, files):
        """A program that never answers holds its run until the time is over. Its file goes behind those that were not held, or they would get no turn."""
        return sorted(files, key=lambda f: self.killed.get(self.key(f), 0))

    def ask(self, key):
        """Counted as killed before it is asked, and no longer once the next one is asked or the run ends."""
        self.killed.pop(self.asking, None); self.asking = key
        if key: self.killed[key] = self.killed.get(key, 0) + 1
        self.write(self.killed_path, self.killed)

    def blocked(self, file, engine):
        self.ask(self.key(file)); given_up = super().blocked(file, engine)
        if not given_up and not file["file"] and "source_directory" not in file: self.folder(file)
        return given_up

    def folder(self, file):
        """Write down the files of an MLX folder before the download. Its names are known only to the Hub, so this is not done for all folders at once."""
        key, place = self.key(file), linux_answers.compare.snapshot(file); there = model_bits.hub_files(file["repo"], file["revision"])[1]; ours = self.fetched.get(key, {}).get("files", [])
        names = [str(place / name) for name in (*model_bits.mlx_shards(there), *(n for n in model_bits.MLX_SIDE_FILES if n in there))]
        self.fetched[key] = dict(repository=str(linux_answers.compare.hub_repo(file)), files=[p for p in names if p in ours or not Path(p).exists()]); self.write(self.fetched_path, self.fetched)


def programs(files):
    """Download the pinned programs that these files need and this computer lacks -> whether one did not come."""
    fell = False
    for runtime, asset in linux_engines.releases().items():
        if not any(f["runtime"] == runtime for f in files) or not linux_engines.missing([asset]): continue
        try: linux_engines.fetch([runtime], "this command", lambda line: print(line, flush=True))
        except (ValueError, OSError, subprocess.SubprocessError) as e: print(f"{runtime}: {e}", flush=True); fell = True
    return fell


def count(files, args, options, deadline):
    """Whether a count failed."""
    asked = answers.arguments(["--missing", "--together", "--backend", "gpu" if args.gpu else "cpu", "--out", str(args.work), *options]); asked.results = args.results; history = History(args.work)
    programs = args.work / "programs"; shutil.rmtree(programs, ignore_errors=True); programs.mkdir()      # those of a run that was killed are still there
    ready = list(answers.plan(history.last(files), asked)); history.expect(ready)
    code = answers.run(ready, asked, deadline, programs, history) if ready else 0
    history.settle(); history.ask(None); shutil.rmtree(programs, ignore_errors=True)
    for note in history.notes: print(note, flush=True)
    return code != 0


def main():
    started = time.monotonic(); p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); folder = lambda s: Path(s).expanduser().resolve()
    p.add_argument("--results", type=folder, required=True); p.add_argument("--hours", type=float, required=True); p.add_argument("--max-gb", type=float, default=4)
    p.add_argument("--work", type=folder); p.add_argument("--view", type=folder); p.add_argument("--gpu", action="store_true"); p.add_argument("--list", action="store_true"); args = p.parse_args()
    args.work = args.work or args.results.parent / ("counts-work-gpu" if args.gpu else "counts-work"); end, deadline = linux_answers.deadlines(started, args.hours)
    for path in (args.results, args.work): path.mkdir(parents=True, exist_ok=True)
    with open(args.work / "lock", "w") as lock:
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: print("Another run is at work in this folder."); return 1
        if not args.list:
            if end <= time.monotonic() or (args.work / "stop").exists(): print("No time, or a file named stop is there."); return 0
            linux_answers.guard(args.work, end)
        files = due(args.view or page(args.work), args.results, args.max_gb, args.gpu)
        for f in files if args.list else (): print(f"{f['bytes'] / 1e9:6.2f} GB  {f['runtime']:10} {f['ref']}")
        print(f"{len(files)} files wait for a count here.", flush=True)
        if args.list: return 0
        lacking = programs(files)
        failed = count(files, args, ["--hours", str(args.hours), "--max-gb", str(args.max_gb)], deadline); left = {f["sha256"] for f in files} - finished(args.results)
    print(f"{len({f['sha256'] for f in files}) - len(left)} counted, {len(left)} left.")
    return int(failed or lacking)


if __name__ == "__main__": sys.exit(main())
