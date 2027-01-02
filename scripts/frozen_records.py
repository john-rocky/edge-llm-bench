"""A small checkout for the tests run by .github/tests.tsv.

These programs find their inputs relative to __file__, including during import
and in child processes. Import the checkout's code beside just the sample. The
tests also export helpers to other suites, so only do this in the test driver.
"""
import atexit
import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def checkout(small=False):
    source = Path(__file__).resolve().parents[1]
    tmp = tempfile.TemporaryDirectory(prefix="frozen-records-")
    atexit.register(tmp.cleanup)
    root = Path(tmp.name)
    if small:
        root = root.resolve()
        working_copy(source, root)
        return root
    scripts = root / "scripts"
    # Several modules use Path.resolve() to find the scripts directory.
    # Give Python files their own real path, including the Android importers.
    for folder in ("scripts", "scripts/cloud_week", "scripts/why_slow", "scripts/engine_bisect_lib",
                   "scripts/history_page", "android/bench", "android/scripts", "android/ddp", "ios/ddp"):
        (root / folder).mkdir(parents=True)
        for path in (source / folder).glob("*.py"):
            shutil.copyfile(path, root / folder / path.name)
    for name in ("scripts/testdata", "scripts/history_page/weekly_lists.json", "ios/BenchmarkApp",
                 "windows/package_cache.ps1", "windows/run_job.ps1", "prompts", "docs", "methodology/endurance.md", "schema", "environment.lock.json", "README.md",
                 "android/engine-pins.json", "android/phone-settings.json", "android/ddp/devices.json"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).symlink_to(source / name, target_is_directory=(source / name).is_dir())
    shutil.copy(source / "bench", root)
    unpack(scripts / "testdata" / "records", root)
    atexit.register(os.chdir, Path.cwd())
    os.chdir(root)
    sys.path[:0] = [str(scripts), str(scripts / "history_page")]
    return root


def unpack(samples, root):
    """Expand only the fixtures, preserving relative paths used by the summary."""
    for path in samples.rglob("*"):
        if not path.is_file():
            continue
        target = root / path.relative_to(samples)
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.name == "captures.json.gz":
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                for name, records in json.load(fh).items():
                    dest = target.parent / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        elif path.suffix == ".gz":
            target.with_suffix("").write_bytes(gzip.decompress(path.read_bytes()))
        else:
            shutil.copyfile(path, target)


def working_copy(source, root):
    """Everything as it lies here, with local edits, and git says the same of it. Only the table of the runs is the sample."""
    runs, raw = "results/summary/device-runs.csv", "results/raw"
    for name in git(source, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".", f":!{raw}").split("\0"):
        if name not in ("", runs) and os.path.lexists(source / name):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, root / name, follow_symlinks=False)
    (root / runs).parent.mkdir(parents=True, exist_ok=True)
    (root / runs).write_bytes(gzip.decompress((source / f"scripts/testdata/records/{runs}.gz").read_bytes()))
    if (source / raw).exists():
        (root / raw).symlink_to(source / raw)
    # An index of its own, which takes the sample and the link for unchanged: programs ask git whether anything was changed here.
    own, common = (Path(source, folder) for folder in git(source, "rev-parse", "--git-dir", "--git-common-dir").splitlines())
    (root / ".git").mkdir()
    for name in ("HEAD", "index"):
        shutil.copyfile(own / name, root / ".git" / name)
    (root / ".git/commondir").write_text(f"{common.resolve()}\n")
    git(root, "update-index", "-z", "--assume-unchanged", "--stdin", said=git(root, "ls-files", "-z", "--", runs, raw))


def git(folder, *words, said=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}       # a hook names the real index there
    return subprocess.run(["git", *words], cwd=folder, env=env, input=said, stdout=subprocess.PIPE, encoding="utf-8", errors="surrogateescape", check=True).stdout
