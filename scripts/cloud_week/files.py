"""The inputs of a plan in the bucket. What is there stays; what is missing goes in once. A model file is streamed from
the Hub through this computer into the bucket and hashed on the way, so no disk has to hold it: matrices/*.files.json
names it by repository, revision, sha256 and size."""
import hashlib
import http.client
import os
import time
import urllib.error
import urllib.parse
import urllib.request

import settings as _  # noqa: F401  (puts the drivers' folders on the path)
import run_ddp
from store import StoreError
import turns

HUB = os.environ.get("BENCH_HUB_ENDPOINT", "https://huggingface.co")


class NoFile(Exception):
    """A file cannot be had. heals = the next call may get it."""

    def __init__(self, words, heals=False):
        super().__init__(words)
        self.heals = heals


class HubFile:
    """One file of the Hub, read from start to end. A lost connection goes on at the byte where it stopped."""

    def __init__(self, hub, size, keep):
        self.url = f"{HUB}/{hub['repo']}/resolve/{hub['revision']}/{urllib.parse.quote(hub['file'])}"
        self.name, self.size, self.keep = f"{hub['repo']}/{hub['file']}", size, keep
        self.at, self.stream, self.sha256 = 0, None, hashlib.sha256()

    def _open(self):
        req = urllib.request.Request(self.url, headers={"Range": f"bytes={self.at}-"} if self.at else {})
        if os.environ.get("HF_TOKEN"):      # not passed on to the storage host the Hub sends us to
            req.add_unredirected_header("Authorization", f"Bearer {os.environ['HF_TOKEN']}")
        self.stream = urllib.request.urlopen(req, timeout=120)
        if self.at and self.stream.status != 206:
            raise NoFile(f"{self.name}: the Hub does not go on in the middle of the file", heals=True)

    def read(self, n):
        waits = list(run_ddp.RETRY_S)
        while True:
            self.keep()
            try:
                if self.stream is None:
                    self._open()
                data = self.stream.read(n)
                if data or self.at == self.size:
                    self.at += len(data)
                    self.sha256.update(data)
                    return data
            except urllib.error.HTTPError as exc:
                if exc.code < 500 and exc.code not in (408, 429):
                    raise NoFile(f"{self.name}: the Hub answers HTTP {exc.code}")
            except (OSError, http.client.HTTPException):
                pass
            self.stream = None
            if not waits:
                raise NoFile(f"{self.name}: the Hub sends no more data after {self.at} of {self.size} bytes", heals=True)
            time.sleep(waits.pop(0))


def put_files(store, push, scratch, log, keep=lambda: None, patient=False):
    """Every file of a push list into the bucket, before anything is paid -> {object: why it cannot be had}: one file that
    is gone costs its own rows and no others. patient = a file the next call may get stops this start instead."""
    lost = {}
    for f in {f["object"]: f for f in push}.values():
        keep()
        try:
            put(store, f, scratch, log, keep)
        except NoFile as exc:
            if exc.heals and patient:
                raise StoreError(str(exc))
            log(str(exc))
            lost[f["object"]] = str(exc)
    return lost


def put(store, f, scratch, log, keep):
    """One file. A name in the bucket carries the sha256 of its content, so a file that is there with its size is the
    right one."""
    name, size = "/" + f["object"], store.size("/" + f["object"])
    if size is not None:
        if f["kind"] == "model" and size != f["bytes"]:
            raise NoFile(f"{f['name']} is in the bucket with {size} bytes, {f['bytes']} are listed")
        return
    if f.get("hub"):
        log(f"{f['name']}: from Hugging Face into the bucket, {f['bytes'] / 1e9:.2f} GB")
        source = HubFile(f["hub"], f["bytes"], keep)

        def right():
            if source.sha256.hexdigest() != f["sha256"]:
                raise NoFile(f"{source.name}: the Hub's file is not the listed one (sha256 {source.sha256.hexdigest()})")
        store.create_stream(name, source.read, f["bytes"], before_last=right)
        return
    path = turns.local_file(f, scratch, run_ddp.run_cell.DEV_DIR)
    if not path:
        raise NoFile(f"{f['name']}: not in the bucket, not on this computer, and no list names its source")
    log(f"{f['name']}: into the bucket, {os.path.getsize(path) / 1e6:.0f} MB")
    with open(path, "rb") as fh:
        store.create_stream(name, fh.read, os.path.getsize(path))
