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
import sys
import tempfile


def checkout():
    source = Path(__file__).resolve().parents[1]
    tmp = tempfile.TemporaryDirectory(prefix="frozen-records-")
    atexit.register(tmp.cleanup)
    root = Path(tmp.name)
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
