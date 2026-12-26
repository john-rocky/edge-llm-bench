"""Where a run keeps its state and its results: a Cloud Storage bucket, or a folder when no cloud device is used.

The bucket only reads, lists and creates. Nothing is overwritten or deleted there, so the account needs no more than
storage.objects.get, storage.objects.list and storage.objects.create. A name that exists cannot be created again: that
refusal decides which of two starts owns a run, and it keeps a job or a hook from starting twice.
"""
from contextlib import suppress
from email.utils import parsedate_to_datetime
from glob import escape, glob
import json
import os
import re
import time
import urllib.parse
import uuid

import settings  # noqa: F401  (puts the drivers' folders on the path)
import run_ddp

API = os.environ.get("BENCH_STORAGE_ENDPOINT", "https://storage.googleapis.com")
PIECE = 32 * 1024 * 1024


class StoreError(RuntimeError):
    pass


class MissingBucket(StoreError):
    def __init__(self, bucket):
        self.bucket = bucket
        super().__init__("there is no bucket <bucket>. Correct the name, or make it: "
                         "gcloud storage buckets create gs://<bucket> --project=<Cloud project>")


def http(method, url, data=None, headers=None, timeout=120):
    """Every call made here may be repeated: a create names its object and says that it must not exist yet."""
    return run_ddp.http_call(method, url, data, headers, again=True, timeout=timeout)


class Bucket:
    """gs://<bucket>[/<prefix>]. A name is relative to <prefix>/edge-llm-bench/<name of the settings>; one that begins
    with "/" is relative to the prefix, where the inputs and the session outputs of the drivers lie."""

    def __init__(self, url, name="week"):
        m = re.fullmatch(r"gs://([a-z0-9][a-z0-9._-]{1,220}[a-z0-9])(?:/(.*?))?/?", url)
        if not m:
            raise SystemExit("bucket: gs://<bucket>[/<prefix>] expected")
        self.bucket, self.prefix, self.ahead = m.group(1), (m.group(2) or "").strip("/"), 0.0
        self.url = f"gs://{self.bucket}" + (f"/{self.prefix}" if self.prefix else "")
        self.root = "/".join(x for x in (self.prefix, "edge-llm-bench", name) if x)

    def now(self):
        """The bucket's clock, so two computers agree on whose turn it is."""
        return time.time() + self.ahead

    def at(self, name):
        return "/".join(x for x in (self.prefix if name.startswith("/") else self.root, name.lstrip("/")) if x)

    def _call(self, method, path, what, of_object=False, **kw):
        """of_object = the call reads one object, and a 404 says that it is not there. Any other 404 speaks of the bucket."""
        status, headers, body = http(method, f"{API}/{path}", **kw)
        date = next((v for k, v in headers.items() if k.lower() == "date"), None)
        if date:
            self.ahead = parsedate_to_datetime(date).timestamp() - time.time()
        if status == 404 and not of_object:
            raise MissingBucket(self.bucket)
        if status >= 400 and status not in (404, 412):
            text = body.decode(errors="replace")
            try:
                text = json.loads(text)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                pass
            raise StoreError(f"{what}: HTTP {status}: {text[:300]}")
        return status, headers, body

    def _object(self, name):
        return f"storage/v1/b/{self.bucket}/o/{urllib.parse.quote(self.at(name), safe='')}"

    def size(self, name):
        """The object's size in bytes, None when it is not there."""
        status, _, body = self._call("GET", self._object(name) + "?fields=size", f"read {name}", of_object=True)
        return None if status == 404 else int(json.loads(body)["size"])

    def read(self, name):
        status, _, body = self._call("GET", self._object(name) + "?alt=media", f"read {name}", of_object=True, timeout=600)
        return None if status == 404 else body

    def read_url(self, url):
        """An object of any bucket this account can read, by its gs:// address."""
        bucket, _, name = url.removeprefix("gs://").partition("/")
        status, _, body = self._call("GET", f"storage/v1/b/{bucket}/o/{urllib.parse.quote(name, safe='')}?alt=media",
                                     f"read {name}", of_object=True, timeout=600)
        if status == 404:
            raise StoreError(f"{name}: not in its bucket")
        return body

    def _pages(self, prefix, fields, **more):
        page = ""
        while True:
            query = urllib.parse.urlencode({"prefix": self.at(prefix), "fields": f"{fields},nextPageToken",
                                            **more, **({"pageToken": page} if page else {})})
            _, _, body = self._call("GET", f"storage/v1/b/{self.bucket}/o?{query}", f"list {prefix}")
            doc = json.loads(body)
            yield doc
            page = doc.get("nextPageToken")
            if not page:
                return

    def _relative(self, name, prefix):
        base = self.at("/" if prefix.startswith("/") else "")
        return ("/" if prefix.startswith("/") else "") + name[len(base):].lstrip("/")

    def list(self, prefix):
        """[(name, bytes)] of everything below prefix, in name order."""
        return sorted((self._relative(item["name"], prefix), int(item["size"]))
                      for doc in self._pages(prefix, "items(name,size)") for item in doc.get("items", []))

    def folders(self, prefix):
        """The names of the folders directly below prefix ("state/")."""
        return sorted(self._relative(p, prefix)[len(prefix):].strip("/")
                      for doc in self._pages(prefix, "prefixes", delimiter="/") for p in doc.get("prefixes", []))

    def create(self, name, data, kind="application/octet-stream"):
        """True when this call made the object, False when another one is there. A repeat after a lost answer meets its
        own object: the same bytes count as made here."""
        query = urllib.parse.urlencode({"uploadType": "media", "name": self.at(name), "ifGenerationMatch": 0})
        status, _, _ = self._call("POST", f"upload/storage/v1/b/{self.bucket}/o?{query}", f"create {name}", data=data,
                                  headers={"Content-Type": kind})
        return self.read(name) == data if status == 412 else True

    def replace(self, name, data, kind):
        """Write over the object. False when the account has no right to: that takes storage.objects.delete."""
        if self.size(name) is not None and not self._may("storage.objects.delete"):
            return False
        query = urllib.parse.urlencode({"uploadType": "media", "name": self.at(name)})
        self._call("POST", f"upload/storage/v1/b/{self.bucket}/o?{query}", f"write {name}", data=data,
                   headers={"Content-Type": kind})
        return True

    def _may(self, permission):
        status, _, body = self._call("GET", f"storage/v1/b/{self.bucket}/iam/testPermissions?permissions={permission}",
                                     "ask for the account's rights")
        return status == 200 and permission in json.loads(body).get("permissions", [])

    def create_stream(self, name, read, size, before_last=None):
        """A large object from read(n), piece by piece. before_last() runs before the last piece is sent and may raise:
        then the object never comes to be. -> True = made here, False = it was there."""
        query = urllib.parse.urlencode({"uploadType": "resumable", "name": self.at(name), "ifGenerationMatch": 0})
        status, headers, _ = self._call("POST", f"upload/storage/v1/b/{self.bucket}/o?{query}", f"create {name}", data=b"",
                                        headers={"X-Upload-Content-Length": str(size)})
        if status == 412:
            return False
        address = next(v for k, v in headers.items() if k.lower() == "location")
        sent = 0
        while sent < size:
            piece = bytearray()
            want = min(PIECE, size - sent)
            while len(piece) < want:
                more = read(want - len(piece))
                if not more:
                    raise StoreError(f"{name}: ended after {sent + len(piece)} of {size} bytes")
                piece += more
            if sent + want == size and before_last:
                before_last()
            status, _, body = http("PUT", address, bytes(piece), {
                "Content-Range": f"bytes {sent}-{sent + want - 1}/{size}"}, timeout=600)
            if status == 412:
                return False
            if status not in (200, 201, 308):
                raise StoreError(f"create {name}: HTTP {status}: {body.decode(errors='replace')[:200]}")
            sent += want
        return True


def sync(fh):
    """Put a small local document on disk before giving it its final name."""
    import fcntl

    fh.flush()
    os.fsync(fh.fileno())
    if hasattr(fcntl, "F_FULLFSYNC"):
        fcntl.fcntl(fh, fcntl.F_FULLFSYNC)


def aside(path, log, reason, *, label=None):
    """Keep the original bytes with a name the readers do not use."""
    target, n = f"{path}.damaged", 1
    while os.path.lexists(target):
        n += 1
        target = f"{path}.{n}.damaged"
    try:
        os.rename(path, target)
    except FileNotFoundError:
        return
    log(f"{label or path}: {reason}, set aside as {os.path.basename(target)}")


def local_doc(path):
    """A missing file is normal. A damaged one is for the caller to handle."""
    try:
        with open(path, "rb") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        return None
    if not isinstance(doc, dict) or not doc:
        raise ValueError("expected a JSON document")
    return doc


class Folder:
    """The same calls on a folder of this computer."""

    def __init__(self, path, log=lambda _: None):
        self.path = self.url = os.path.abspath(path)
        self.log = log

    def damaged(self, name):
        return bool(glob(escape(self._file(name)) + "*.damaged"))

    def mtime(self, name):
        return os.path.getmtime(self._file(name))

    def aside(self, name, reason="unreadable document"):
        aside(self._file(name), self.log, reason, label=name)

    def document(self, name):
        path = self._file(name)
        try:
            return local_doc(path)
        except ValueError:
            import fcntl

            # Another reader may already have moved the bad file and made room for a new one.
            fd = os.open(os.path.dirname(path), os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    return local_doc(path)
                except ValueError:
                    self.aside(name)
                    return None
            finally:
                os.close(fd)

    def now(self):
        return time.time()

    def _file(self, name):
        return os.path.join(self.path, name.lstrip("/"))

    def size(self, name):
        return os.path.getsize(self._file(name)) if os.path.isfile(self._file(name)) else None

    def read(self, name):
        try:
            with open(self._file(name), "rb") as fh:
                return fh.read()
        except FileNotFoundError:
            return None

    def list(self, prefix):
        top = self._file(prefix)
        found = []
        for folder, _, files in os.walk(top):
            for file in files:
                if not file.endswith((".part", ".damaged")):
                    path = os.path.join(folder, file)
                    with suppress(FileNotFoundError):  # another start can set a file aside
                        found.append((os.path.relpath(path, self.path), os.path.getsize(path)))
        return sorted(found)

    def folders(self, prefix):
        try:
            return sorted(e.name for e in os.scandir(self._file(prefix)) if e.is_dir())
        except FileNotFoundError:
            return []

    def create(self, name, data, kind=None):
        path = self._file(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        part = f"{path}.{uuid.uuid4().hex}.part"    # no name twice: a leftover one can still be the stored document
        with open(part, "xb") as fh:
            fh.write(data)
            if name.endswith(".json"):
                sync(fh)
        try:
            os.link(part, path)     # fails when the name is taken: of two starts one wins
        except FileExistsError:
            return self.read(name) == data
        finally:
            os.remove(part)
        return True


def write_doc(store, name, doc):
    """A small JSON document -> False when the name is taken by other content."""
    return store.create(name, (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode(), "application/json")


def read_doc(store, name):
    if isinstance(store, Folder):
        return store.document(name)
    data = store.read(name)
    return None if data is None else json.loads(data)
