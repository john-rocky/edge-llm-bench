"""./bench cloud-week --first --stand-in: a whole first run on this computer, with no account, no phone and no network.

The program and the list of the first run are the real ones; only the list's pauses between launches are left out. Google's services,
the Hub, the phone, its engines, the model files and so every number are made up: the stand-in of fake_cloud.py, which the tests use
too. What is left is one folder with the page, the short text and the records, and each of these two and the last line say that the
numbers are made up.
"""
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sys
import tempfile
import time

import fake_cloud
import settings
import run_ddp

NAME = "cloud-week-stand-in"
MADE_UP = "made-up numbers from the stand-in"
LIST = settings.FIRST_LISTS["android"]
BANNER = ('<p style="position:sticky;top:0;z-index:99;margin:0;padding:10px;background:#b00020;color:#fff;'
          f'font:bold 16px sans-serif;text-align:center">{MADE_UP.upper()}. Nothing on this page was measured.</p>'
          '<style>:root{--top:40px}@media (max-width:640px){:root{--top:60px}}</style>')     # for heads that stick at var(--top, 0)


def new_folder():
    """NAME here, else NAME-2 and so on: what an earlier run left stays, and two runs at once get one each."""
    for number in itertools.count(1):
        folder = Path(NAME if number == 1 else f"{NAME}-{number}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            pass
        except OSError as exc:
            sys.exit(f"cloud-week: no folder can be made here ({exc.strerror}); start it in a folder that you may write to")


def week(scratch, results):
    """The settings and the list of the run, with the models already in the made-up bucket."""
    fake = fake_cloud.Fake(scratch / "lab")
    (fake.folder / "index.json").write_text(json.dumps({"releases": [], "latest": {}}))     # no release newer than the pinned ones
    (scratch / LIST).parent.mkdir(parents=True)
    # Keep the published file identities so the page knows the bits. No model weights are needed.
    rows = re.sub(r" cooldown=\d+", " cooldown=0", Path(settings.ROOT, LIST).read_text())
    (scratch / LIST).write_text(rows)
    files = Path(LIST).with_suffix(".files.json")
    shutil.copyfile(Path(settings.ROOT, files), scratch / files)
    for models in json.loads((scratch / files).read_text()).values():
        for name, info in models.items():
            fake.cached_model(f"{run_ddp.INPUTS}/models/{info['sha256']}/{name}", info)
    (scratch / settings.FILE).write_text(json.dumps({
        "project": "made-up-project", "bucket": "gs://made-up-bucket", "devices": ["m1q-36"], "new_models": False,
        "dollars_per_minute": settings.PRICE, "results": str(results.resolve())}))
    return fake


def mark(results):
    """The page and the short text say it themselves: somebody may get one of them without the lines that were printed."""
    page = results / "page/index.html"
    if page.is_file():
        html = re.sub(r"<title>[^<]*</title>", f"<title>{MADE_UP.capitalize()}</title>", page.read_text(encoding="utf-8"), count=1)
        html, found = re.subn(r"<body[^>]*>", lambda tag: tag[0] + BANNER, html, count=1)
        page.write_text(html if found else BANNER + html, encoding="utf-8")
    for text in (*results.glob("page/digest.txt"), *results.glob("raw/*/digest.txt")):      # ./bench digest --run shows the second
        said = re.sub(r" ?https://storage\.cloud\.google\.com/made-up-bucket/\S+", "", text.read_text(encoding="utf-8"))  # leads nowhere
        text.write_text(f"{MADE_UP.capitalize()}: nothing here was measured.\n{said}", encoding="utf-8")


def stop(*_):
    raise KeyboardInterrupt


def main():
    signal.signal(signal.SIGINT, stop)
    for number in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(number) != signal.SIG_IGN:      # nohup
            signal.signal(number, stop)
    # nothing of the reader's own setup takes part: not a project or a bucket, not a pin, not a token, and no proxy between
    for name in [name for name in os.environ if name.startswith("BENCH_")] + ["CI", "HF_TOKEN"]:
        os.environ.pop(name, None)
    os.environ.update(NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
    results = new_folder()
    fake = process = code = scratch = None
    try:
        (results / "MADE-UP.txt").write_text(f"Everything in this folder is made up by ./bench cloud-week --first --stand-in: {MADE_UP}.\n"
                                             "Nothing here was measured. Delete the folder when you have seen it.\n")
        scratch = Path(os.path.realpath(tempfile.mkdtemp(prefix=f"{NAME}-")))
        # What a part of the run makes for itself lies below this folder too: a part that a stop ends at once does not clean up.
        (scratch / "tmp").mkdir()
        os.environ["TMPDIR"] = str(scratch / "tmp")
        tempfile.tempdir = None
        print(f"cloud-week: {MADE_UP}: Google's services, the Hub, the phone and the model files are stand-ins on this computer. "
              "No account, no phone, no network, nothing billed.", flush=True)
        fake = week(scratch, results)
        process = fake.start(scratch / settings.FILE, "--first", cwd=os.getcwd(), FAKE_OWN_LIST="1")
        for line in process.stdout:
            print(line, end="", flush=True)
        code = process.wait()
    except KeyboardInterrupt:
        pass
    finally:
        if process and process.poll() is None:
            process.kill()
            process.wait()
        if fake:
            until = time.time() + 3
            while fake.at_work and time.time() < until:     # a job of the made-up phone still writes below scratch
                time.sleep(0.1)
            fake.server.shutdown()
            fake.server.server_close()
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    if code is None:        # stopped by hand: half a run is of no use to anybody
        shutil.rmtree(results, ignore_errors=True)
        print(f"cloud-week: {MADE_UP}: stopped, and nothing of it is left", flush=True)
        return 1
    mark(results)
    print(f"cloud-week: {MADE_UP}: {last_line(results, code)}", flush=True)
    return code


def last_line(results, code):
    """Point to the files this run made."""
    page, text = results / "page/index.html", results / "page/digest.txt"
    if not page.is_file():
        return f"the run made no page (exit code {code}, see above); what it left is in {results}"
    short = f"text: {text}" if text.is_file() else "not made: the short text"
    return ("nothing was measured, and the minutes and dollars are made up too (./bench cloud-week --first --dry-run says what a real "
            f"run costs). page: {page}; {short}; delete {results} when you have seen it")
