#!/usr/bin/env python3
"""Does a new llama.cpp release still work with the launches of the weekly text rows? Its own Linux build answers here, before a phone does.

  python3 scripts/llama_release_check.py b13642 --pinned b13368 --cache DIR

The new build and the pinned one do the same two things and have to come out alike:

1. android/bench/llama_two_pass.sh runs around the release's llama-server, under a phone's shell, with a model of 19 MB and each task
   in TASKS. The script has to find the server in its log, get both answers and end by itself, and the runner's parser has to read
   the same things from both. windows/run_job.ps1 looks for the server in the same log with a pattern of its own: it is tried too.
2. The server counts the tokens of each task's prompt for every model file of the phones' weekly llama.cpp lines, with the file's own
   tokenizer and chat template and the request that a phone sends; files that are alike in all three are counted once. Only the head
   of a model file is fetched: no weights.

Exit code 0: alike. 1: something is different, twice in a row. 2: it could not be tried, so nothing is known of the release. The last line
of the output is one sentence that says which, and it names no path of this machine. All of it ends within TIME seconds, the servers too.

DIR keeps what was fetched: the archives, each checked against the SHA-256 in releases/index.json or, for a build that is not in there,
the one GitHub states; the small model; the heads. What is there already is not fetched again. It has to be on a disk: the hole behind a
head takes no room there, and in a file system in memory it takes as much as the model once a server has read it.

It needs Linux on x86-64 and a phone's shell and tools in one folder, TWO_PASS_PHONE_TOOLS or phone-tools in the home folder: mksh as sh
(a static one is in the package mksh of Debian and Ubuntu, usr/lib/x86_64-linux-musl/bin/mksh), and toybox
(https://landley.net/toybox/bin/) with links to it named cat, grep, kill, nc, rm and sleep.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "android/bench")]

import dashboard_plan  # noqa: E402
import parsers  # noqa: E402
import run_cell  # noqa: E402
import upstream_index  # noqa: E402
import validate_cells  # noqa: E402

TASKS = ("short-chat", "long-context-1024-gen256", "long-context-2048-gen256")
TOOLS = ("sh", "cat", "grep", "kill", "nc", "rm", "sleep")
TIME, LAUNCH_LIMIT = 540, 120      # seconds for everything, and for the start and for each pass of one launch
REPLY, CONTEXT = 8, 4096        # tokens
HUB = "https://huggingface.co"
SMALL = {"name": "stories15M-q4_0.gguf", "bytes": 19077344, "sha256": "66967fbece6dbe97886593fdbb73589584927e29119ec31f08090732d1861739",
         "url": f"{HUB}/ggml-org/models/resolve/499bc8821c6b12b4e53c5bffcb21ec206f212d81/tinyllamas/stories15M-q4_0.gguf"}


class NotTried(Exception):
    """Nothing is known of the release: exit code 2."""


class Different(Exception):
    """The release does something else than the pinned one: exit code 1."""


# ---------------------------------------------------------------------------------------------- what it needs

def phone_tools(home=None):
    """The folder with a phone's shell and tools."""
    said = os.environ.get("TWO_PASS_PHONE_TOOLS")
    folder = Path(said) if said else Path(home or Path.home()) / "phone-tools"
    missing = [name for name in TOOLS if not os.access(folder / name, os.X_OK)]
    if missing:
        raise NotTried(f"a phone's shell is missing here: {'TWO_PASS_PHONE_TOOLS' if said else 'phone-tools in the home folder'} has no "
                       f"{', '.join(missing)}")
    return folder


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def fetched(url, file, cache):
    """FILE ({"name", "bytes", "sha256"}) from the cache folder, or from URL into it."""
    path = Path(cache) / file["name"]
    if path.is_file() and sha256(path) == file["sha256"]:
        return path
    with tempfile.TemporaryDirectory(prefix="fetch-", dir=cache) as folder:
        part = Path(folder) / "part"
        upstream_index.download(url, file, part)
        os.replace(part, path)
    return path


def archive_of(build, index):
    """{"name", "bytes", "sha256"} of the build's plain Linux archive: from the index, or as GitHub states it."""
    name = upstream_index.LLAMA_ARCHIVES["linux-x64"].format(tag=build)
    entry = index.get(upstream_index.RELEASES, {}).get(upstream_index.RUNTIME, {}).get(build) or {}
    found = next((a for a in entry.get("archives", ()) if a["platform"] == "linux-x64"), None)
    if not found:
        url = f"https://api.github.com/repos/{upstream_index.LLAMA}/releases/tags/{build}"
        with urlopen(Request(url, headers={"Accept": "application/vnd.github+json"}), timeout=60) as answer:
            asset = next((a for a in json.load(answer)["assets"] if a["name"] == name), None)
        if not asset or not str(asset.get("digest")).startswith("sha256:"):
            raise NotTried(f"the release page of {build} has no {name} with a SHA-256")
        found = {"name": name, "bytes": asset["size"], "sha256": asset["digest"][len("sha256:"):]}
    return found


def unpacked(archive, folder):
    """The folder with llama-server after ARCHIVE was unpacked into FOLDER."""
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(folder, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    server = next(Path(folder).rglob("llama-server"), None)
    if not server:
        raise Different(f"{Path(archive).name} has no llama-server")
    return server.parent


class Cut(Exception):
    """The bytes end before the head does."""


def read_head(data):
    """(how many bytes of a GGUF file stand before its weights: the metadata and the list of tensors, the SHA-256 of what the metadata
    says of the tokenizer and the chat template)."""
    at, align, words = 0, 32, hashlib.sha256()

    def take(n):
        nonlocal at
        if at + n > len(data):
            raise Cut
        at += n
        return data[at - n:at]

    def number(form):
        return struct.unpack(f"<{form}", take(struct.calcsize(f"<{form}")))[0]

    forms = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}

    def value(kind):
        if kind == 8:
            return take(number("Q"))
        if kind != 9:
            return number(forms[kind])
        inner, count = number("I"), number("Q")
        if inner in forms:
            take(struct.calcsize(f"<{forms[inner]}") * count)
        else:
            for _ in range(count):
                value(inner)
        return None

    if take(4) != b"GGUF":
        raise NotTried("a model file of the weekly lists is no GGUF file")
    number("I")
    tensors, keys = number("Q"), number("Q")
    for _ in range(keys):
        began = at
        name, got = take(number("Q")), value(number("I"))
        if name == b"general.alignment":
            align = got
        if name.startswith(b"tokenizer."):
            words.update(data[began:at])
    for _ in range(tensors):
        take(number("Q"))
        take(8 * number("I") + 12)      # its shape, its type and its place
    return (at + align - 1) // align * align, words.hexdigest()


def head_of(model, file, cache):
    """(the head of the model file with a hole as long as its weights behind it, which a server loads and knows its tokenizer by, and
    what read_head says of the tokenizer)."""
    name = f"head-{model}-{file}".replace("/", "_")
    path = next(Path(cache).glob(f"{name}.*"), None)
    if path:
        return path, path.suffix
    data, end = b"", None
    while end is None:
        part = Request(f"{HUB}/{model}/resolve/main/{file}", headers={"Range": f"bytes={len(data)}-{len(data) + (8 << 20) - 1}"})
        with urlopen(part, timeout=60) as answer:
            whole = int(answer.headers["Content-Range"].rpartition("/")[2])
            data += answer.read()
        try:
            end, words = read_head(data)
        except Cut:
            if len(data) >= whole:
                raise NotTried(f"{model}/{file} ends before its tensors") from None
    path = Path(cache) / f"{name}.{words[:16]}"
    with tempfile.TemporaryDirectory(prefix="fetch-", dir=cache) as folder:
        part = Path(folder) / "part"
        with open(part, "wb") as stream:
            stream.write(data[:end])
            stream.truncate(whole)
        os.replace(part, path)
    return path, path.suffix


def weekly_files(root):
    """[(model, file)] of the llama.cpp text lines in the weekly lists of the phones."""
    found = {}
    for device in json.loads((root / "ops/dashboard-v1/schedule.json").read_text(encoding="utf-8"))["devices"].values():
        for entry in dashboard_plan.plan_entries(device) if device["platform"] == "android" else ():
            for raw in (root / entry["cells"]).read_text(encoding="utf-8").splitlines():
                line = raw.partition("#")[0].strip()
                _, runtime, model, task, opts = validate_cells.parse_line(line) if line else (None,) * 4 + ({},)
                if runtime == "llama.cpp" and task in TASKS and opts.get("file"):
                    found[model, opts["file"]] = None
    return list(found)


# ---------------------------------------------------------------------------------------------- the two things

class Servers:
    """Every process this program starts: it ends at END, and stop() ends it before."""

    def __init__(self, end):
        self.end, self.running, self.over = end, [], False

    def left(self):
        if self.over or self.end - time.time() < 1:
            raise NotTried(f"it was not over after {TIME // 60} minutes")
        return self.end - time.time()

    def start(self, command, **more):
        # `timeout` ends it even when this program was killed and cannot; a group of its own, so that stop() reaches its children
        limit = [shutil.which("timeout") or "timeout", "-k", "5", str(int(self.left()) + 1)]
        # Python ignores SIGPIPE, and so do they: when nobody reads the script's lines any more, it goes on and stops its server
        one = subprocess.Popen([*limit, *map(str, command)], stdin=subprocess.DEVNULL, start_new_session=True, restore_signals=False, **more)
        self.running.append(one)
        return one

    def stop(self, one=None):
        """One of them, or all: then none starts any more."""
        self.over = self.over or one is None
        for process in [one] if one else list(self.running):
            for sign in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(process.pid, sign)
                    process.wait(10)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    pass
            if process in self.running:
                self.running.remove(process)

    def side_by_side(self, work, folders):
        """{build: work(build, its folder)}, for all builds at once: the same load of the machine for both."""
        with ThreadPoolExecutor(len(folders)) as pool:
            try:
                jobs = {build: pool.submit(work, build, folder) for build, folder in folders.items()}
                return {build: job.result() for build, job in jobs.items()}
            except BaseException:
                self.stop()     # the pool waits for its threads, and they wait for these processes
                raise


def request_of(task, model, file):
    """The request that a phone sends for this row, as the runner writes it."""
    path = run_cell.two_pass_files(task, f"{run_cell.DEV_DIR}/models/{model}_{file}".replace("/", "_"))["request"][0]
    return Path(path).read_bytes()


def launched(folder, request, small, tools, servers, room):
    """llama_two_pass.sh around the llama-server in FOLDER -> what a runner reads from it, and the server's log."""
    script = Path(room) / run_cell.TWO_PASS_SCRIPT
    script.write_bytes((ROOT / "android/bench" / run_cell.TWO_PASS_SCRIPT).read_bytes())    # it writes beside itself
    sent = Path(room) / "request.http"
    sent.write_bytes(request)
    one = servers.start([tools / "sh", script, sent, 0, LAUNCH_LIMIT, folder, "-m", small, "-c", CONTEXT, "-n", REPLY, "-t", 1,
                         "--override-kv", f"llama.context_length=int:{CONTEXT}", *parsers.LLAMA_SAMPLER_FLAGS.split(),
                         *parsers.LLAMA_SERVER_FLAGS.split()],
                        env={"PATH": str(tools), "LD_LIBRARY_PATH": str(folder)}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        console = one.communicate(timeout=servers.left())[0].decode(errors="replace")
    except subprocess.TimeoutExpired:
        console = ""
        servers.left()
    finally:
        servers.stop(one)
    log = console.partition("===TWO_PASS server log===\n")[2]
    try:
        passes, checks, _, launch = parsers.llama_two_pass_results(console, CONTEXT, REPLY)
    except (KeyError, TypeError, ValueError, IndexError) as error:
        return {"end": f"the runner cannot read the answer ({type(error).__name__} {error})"}, log
    return {"end": launch["why"], "exit code of the server": launch["stopped"], "flags": sorted(checks["protocolFlags"]),
            "values read": [sorted(k for k, v in one.items() if v is not None) for one in passes],
            "prompt tokens": [one.get("promptTokenCount") for one in passes],
            "reply tokens": [one.get("generatedTokenCount") for one in passes]}, log


def windows_finds(log):
    """The port that windows/run_job.ps1 takes from the server's log, None where its pattern does not find one."""
    text = (ROOT / "windows/run_job.ps1").read_text(encoding="utf-8")
    pattern = re.search(r"Read-SharedText \$S\.engineLog\), '([^']+)'\)", text)
    if not pattern:
        raise NotTried("windows/run_job.ps1 has no pattern for the server's log where this program looks for it")
    found = re.search(pattern[1], log)
    return found and found[1]


def post(port, path, body, timeout):
    with urlopen(Request(f"http://127.0.0.1:{port}{path}", body, {"Content-Type": "application/json"}), timeout=timeout) as answer:
        return json.load(answer)


def counted(folder, head, requests, servers, log):
    """{task: tokens of its prompt} by the llama-server in FOLDER with this head of a model file. requests: {task: what a phone sends}."""
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    with open(log, "wb") as out:
        # nothing is computed: no warm-up, and no weights are read or put into another order
        one = servers.start([folder / "llama-server", "-m", head, "-c", 512, "-t", 1, "--no-warmup", "--no-repack", "--host", "127.0.0.1",
                             "--port", port], env={**os.environ, "LD_LIBRARY_PATH": str(folder)}, stdout=out, stderr=subprocess.STDOUT)
    until = time.time() + LAUNCH_LIMIT
    try:
        while True:
            try:
                with urlopen(f"http://127.0.0.1:{port}/health", timeout=5):
                    break
            except (OSError, HTTPError):
                if one.poll() is not None:
                    return dict.fromkeys(requests, f"the server ended with exit code {one.returncode}")
                if time.time() > until:
                    return dict.fromkeys(requests, f"the server was not ready after {LAUNCH_LIMIT} s")
                servers.left()
                time.sleep(0.2)
        out = {}
        for task, request in requests.items():
            try:
                out[task] = post(port, "/v1/chat/completions/input_tokens", request.partition(b"\r\n\r\n")[2], servers.left())["input_tokens"]
            except (OSError, HTTPException, KeyError, ValueError) as error:
                if not isinstance(error, HTTPError):        # the connection broke: did the server?
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        one.wait(5)
                servers.left()
                ended = one.poll() is not None
                out[task] = (f"the server ended with exit code {one.returncode}" if ended else
                             f"no count ({type(error).__name__}{f' {error.code}' if isinstance(error, HTTPError) else ''})")
        return out
    finally:
        servers.stop(one)


# ---------------------------------------------------------------------------------------------- the answer

def compare_launches(build, pinned, task, before, now):
    """Nothing where a launch with the new build gave what one with the pinned build gave; Different or NotTried, in words, else.

    before, now: (what launched() read, the port that Windows finds)"""
    (said, port), (read, new_port) = before, now
    if said["end"] != "ok" or said["flags"] or not port:
        why = said["end"] if said["end"] != "ok" else ", ".join(said["flags"]) or "windows/run_job.ps1 does not find its server"
        raise NotTried(f"the pinned {pinned} does not come through {task} here either ({why})")
    if read["end"] != "ok":
        raise Different(f"{run_cell.TWO_PASS_SCRIPT} does not come through {task} with {build}, and does with {pinned}: {read['end']}")
    for what in said:
        if read[what] != said[what]:
            raise Different(f"{task} with {run_cell.TWO_PASS_SCRIPT}: {what} {read[what]} with {build}, {said[what]} with {pinned}")
    if not new_port:
        raise Different(f"windows/run_job.ps1 does not find the server of {build} in its log, and does find that of {pinned}")


def compare_counts(build, pinned, model, file, before, now):
    """The same for the prompt lengths of one model file, {task: tokens} by the pinned build and by the new one."""
    for task, tokens in before.items():
        if not isinstance(tokens, int):
            raise NotTried(f"the pinned {pinned} does not count the prompt of {task} with {model} {file}: {tokens}")
        if now[task] != tokens:
            said = now[task] if isinstance(now[task], str) else f"{now[task]} tokens"
            raise Different(f"the prompt of {task} with {model} {file}: {said} with {build}, {tokens} tokens with {pinned}")


def twice(ask, compare):
    """compare(ask()); a difference counts when it comes a second time: a machine that was full for a moment makes one as well."""
    try:
        return compare(ask())
    except Different as error:
        first = str(error)
    print(f"once more: {first}", flush=True)
    try:
        return compare(ask())
    except Different as error:
        if str(error) == first:
            raise
        raise NotTried(f"it differs in another way each time ({first}; {error})") from None


def tried(build, pinned, cache, index, servers, room):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise NotTried(f"the release's Linux build does not run here ({platform.system()} {platform.machine()})")
    tools, files = phone_tools(), weekly_files(ROOT)
    if not files:
        raise NotTried("the weekly lists have no llama.cpp text line of a phone")
    small, folders = fetched(SMALL["url"], SMALL, cache), {}
    for one in (pinned, build):
        archive = archive_of(one, index)
        folders[one] = unpacked(fetched(f"{upstream_index.DOWNLOAD}/{one}/{archive['name']}", archive, cache), Path(room) / one)
    for folder in folders.values():
        (folder / "room").mkdir()
    for task in TASKS:
        request = request_of(task, "stories", SMALL["name"])

        def launch(one, folder):
            read, log = launched(folder, request, small, tools, servers, folder / "room")
            print(f"{one} {task}: {json.dumps(read)}", flush=True)
            return read, windows_finds(log)
        twice(lambda: servers.side_by_side(launch, folders), lambda got: compare_launches(build, pinned, task, got[pinned], got[build]))
    seen = {}
    for model, file in files:
        (head, words), requests = head_of(model, file, cache), {task: request_of(task, model, file) for task in TASKS}
        like = seen.setdefault((words, *requests.values()), f"{model} {file}")
        if like != f"{model} {file}":
            print(f"{model} {file}: the tokenizer, the template and the requests are those of {like}", flush=True)
            continue

        def count(_, folder):
            return counted(folder, head, requests, servers, folder / "room/server.log")

        def compare(got):
            print(f"{model} {file}: {json.dumps(got)}", flush=True)
            compare_counts(build, pinned, model, file, got[pinned], got[build])
        twice(lambda: servers.side_by_side(count, folders), compare)
    return (f"{build} does as {pinned} in the launches of the text rows: {len(TASKS)} tasks in two passes, and the same prompt lengths for "
            f"{len(files)} model files with {len(seen)} different tokenizers or templates")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("build", help="the new release's build tag, b13642")
    ap.add_argument("--pinned", required=True, help="the build tag to compare with")
    ap.add_argument("--cache", required=True, help="the folder that keeps what is fetched")
    ap.add_argument("--index", default=str(ROOT / "releases/index.json"), help="the release index with the archives' SHA-256")
    a = ap.parse_args(argv)
    servers = Servers(time.time() + TIME)

    def told(sign, _):
        raise NotTried("it was told to end" if sign != signal.SIGALRM else f"it was not over after {TIME // 60} minutes")
    before = {sign: signal.signal(sign, told) for sign in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGALRM)}
    signal.alarm(TIME)
    room = None
    try:
        room = tempfile.mkdtemp(prefix="llama-release-")
        for tag in (a.build, a.pinned):
            if not upstream_index.BUILD.fullmatch(tag):
                raise NotTried(f"{tag} is no build tag of llama.cpp")
        Path(a.cache).mkdir(parents=True, exist_ok=True)
        code, said = 0, tried(a.build, a.pinned, a.cache, json.loads(Path(a.index).read_text(encoding="utf-8")), servers, room)
    except Different as error:
        code, said = 1, str(error)
    except NotTried as error:
        code, said = 2, f"{a.build} was not tried: {error}"
    except (Exception, SystemExit) as error:
        # no network, a full disk, or a fault of this program: the error's own text may name a path
        traceback.print_exc()
        why = error.code if isinstance(error, HTTPError) else getattr(error, "strerror", None) or ""
        code, said = 2, f"{a.build} was not tried: {type(error).__name__} {why}".rstrip()
    finally:
        signal.alarm(0)
        for sign in before:
            signal.signal(sign, signal.SIG_IGN)
        servers.stop()
        if room:
            shutil.rmtree(room, ignore_errors=True)
        for sign, handler in before.items():
            signal.signal(sign, handler)
    print(" ".join(said.split()), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
