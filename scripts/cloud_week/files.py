"""The inputs of a plan in the bucket. What is there stays; what is missing goes in once. A model file is streamed from
the Hub through this computer into the bucket and hashed on the way, so no disk has to hold it: matrices/*.files.json
names it by repository, revision, sha256 and size."""
import functools
import hashlib
import http.client
import json
import os
import re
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


def token():
    """The Hugging Face token of the environment, or ""."""
    given = os.environ.get("HF_TOKEN", "").strip()
    if not re.fullmatch("[!-~]*", given):       # Python's own error for such a header shows the token
        raise NoFile("HF_TOKEN holds a character that no token has")
    return given


def ask(url, headers, seconds=120):
    """Opens an address of the Hub, with the token if there is one. It is not passed on to the storage host that the Hub sends us to."""
    req = urllib.request.Request(url, headers=headers)
    if given := token():
        req.add_unredirected_header("Authorization", f"Bearer {given}")
    return urllib.request.urlopen(req, timeout=seconds)


def refuse(name, exc):
    """Raises what a second try does not change. 401 or 403 is also the answer for a repository that is not public."""
    if exc.code < 500 and exc.code not in (408, 429):
        why = (", with your HF_TOKEN" if token() else ", and HF_TOKEN is not set") if exc.code in (401, 403) else ""
        raise NoFile(f"{name}: the Hub answers HTTP {exc.code}{why}")


DOWN = []       # what the Hub did not answer, after all tries


def short_answer(name, url, read, headers={}):
    """What read makes of a short answer of the Hub. When it was down for one question, it is asked the next one only once."""
    for wait in (*(() if DOWN else run_ddp.RETRY_S[:2]), None):
        try:
            with ask(url, headers, 20) as answer:
                return read(answer)
        except urllib.error.HTTPError as exc:
            refuse(name, exc)
        except (OSError, http.client.HTTPException, ValueError):
            pass
        time.sleep(wait or 0)
    DOWN.append(name)
    raise NoFile(f"{name}: the Hub does not answer", heals=True)


def on_hub(repo, file):
    """{sha256, bytes, revision} of a model file as the Hub has it now."""
    name = f"{repo}/{file}"
    info = short_answer(name, f"{HUB}/api/models/{repo}?blobs=true", json.load)
    entry = next((f for f in info.get("siblings") or () if f["rfilename"] == file), None)
    if not entry or not entry.get("lfs"):
        raise NoFile(f"{name}: the Hub has no model file of this name")
    return {"sha256": entry["lfs"]["sha256"], "bytes": entry["lfs"]["size"], "revision": info["sha"]}


@functools.lru_cache(maxsize=None)
def first_byte(name, url):
    """Asks for the first byte of a file, once for all phones of a dry run -> why the Hub does not give it, or ""."""
    try:
        short_answer(name, url, lambda answer: answer.read(1), {"Range": "bytes=0-0"})
    except NoFile as exc:
        return str(exc)
    return ""


def unreadable(push):
    """What put_files would say if nothing were in the bucket, for a dry run: it needs no account and copies nothing."""
    return {f["object"]: why for f in push if f.get("hub") and (why := first_byte(*address(f["hub"])))}


def address(hub):
    return f"{hub['repo']}/{hub['file']}", f"{HUB}/{hub['repo']}/resolve/{hub['revision']}/{urllib.parse.quote(hub['file'])}"


class HubFile:
    """One file of the Hub, read from start to end. A lost connection goes on at the byte where it stopped."""

    def __init__(self, hub, size, keep):
        (self.name, self.url), self.size, self.keep = address(hub), size, keep
        self.at, self.stream, self.sha256 = 0, None, hashlib.sha256()

    def _open(self):
        self.stream = ask(self.url, {"Range": f"bytes={self.at}-"} if self.at else {})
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
                refuse(self.name, exc)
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
