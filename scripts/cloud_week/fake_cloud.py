#!/usr/bin/env python3
"""Cloud Storage, Device Run and the Hugging Face Hub on this computer, for the tests of ./bench cloud-week (test_week.py) and for
./bench cloud-week --first --stand-in (stand_in.py).

A job runs the repository's real ddp_cell.sh in a folder of its own, with engines that only print. The storage allows
get, list and create, as the smallest account does. `paid` holds every session that really began: what a cloud bills.

    fake_cloud.py week <arguments>     ./bench cloud-week against the server of $FAKE_CLOUD, with short waits
"""
import datetime
from email.utils import format_datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / "scripts"), str(ROOT / "android/bench"), str(ROOT / "android/ddp"), str(ROOT / "android/scripts")]
DEV_DIR = "/data/local/tmp/llmbench"
MINUTES = 4             # what a finished job bills
PHONES = {"m1q-36": ("SM-S942U1", "m1q", "SM8850"), "tokay-35": ("Pixel 9", "tokay", "Tensor G4")}

ENGINE = r'''#!/bin/sh
# %(build)s: prints what the real tool prints, with the speeds of this build
case "$*" in *_crash.gguf*) echo "cannot load the model"; exit 3 ;; esac
case "$*" in *_flaky.*) [ -f "$FAKE_OUTPUT/recovered" ] || { echo >> "$FAKE_OUTPUT/starts"; [ $(($(wc -l < "$FAKE_OUTPUT/starts") %% 4)) != 3 ] || exit 139; } ;; esac      # every fourth start
case "$*" in *_once.*) echo >> "$FAKE_OUTPUT/once"; [ $(wc -l < "$FAKE_OUTPUT/once") = 1 ] || exit 139 ;; esac      # the first start alone
case "$*" in *"-n 0 "*) KIND=prompt ;; *"-p 0 "*) KIND=reply ;; *) KIND=litert ;; esac
case "$*" in *"--device none"*) KIND=$KIND-cpu ;; esac      # llama.cpp's build for Snapdragon, kept on the CPU
case "${0##*/}" in llama-*)     # it takes the best CPU part beside the tool and in the folder it is started from; a file holds its score
  BEST=0; PART=
  for F in "$(cd "${0%%/*}" && pwd)"/libggml-cpu-*.so "$PWD"/libggml-cpu-*.so; do
    [ -f "$F" ] && read -r SCORE < "$F" && [ "$SCORE" -gt "$BEST" ] && { BEST=$SCORE; PART=$F; }
  done
  [ -z "$PART" ] || echo "load_backend: loaded CPU backend from $PART" ;;
esac
case "$*" in *"--device none"*)      # what the file for the GPU says of a launch that is held on the CPU
  sed -E 's/"n_gpu_layers": [0-9]+/"n_gpu_layers": 0/; s/"devices": "[^"]*"/"devices": "none"/' "$FAKE_OUTPUT/%(build)s.$KIND" ;;
*) cat "$FAKE_OUTPUT/%(build)s.$KIND" ;; esac
sleep 1.1
'''
EXECUTORCH = """PyTorchObserver {"prefill_token_per_sec":%(prompt)s,"decode_token_per_sec":%(reply)s,"prompt_tokens":1024,\
"generated_tokens":255,"model_load_start_ms":1000,"model_load_end_ms":1500,"inference_start_ms":2000,"inference_end_ms":%(end)d,\
"model_execution_start_ms":0,"model_execution_end_ms":0,"prompt_eval_end_ms":%(first)d,"first_token_ms":%(first)d,\
"aggregate_sampling_time_ms":10,"aggregate_model_execution_time_ms":0,"SCALING_FACTOR_UNITS_PER_SECOND":1000}
ET_NATIVE_BENCH_OK requested_prefill=1024 requested_decode=256 prefill_tokens=1024 prefill_calls=1 prefill_chunks=1 prefill_forwards=1 \
sampled_from_prefill=1 decode_forward_steps=255 generated_tokens=256 token_callbacks=255 ignore_eos=1 sampler=greedy seed=0 vocab=151936 \
ids_head=85364 max_seq_len=2048 max_context_len=2048 enable_dynamic_shape=1 use_kv_cache=1
"""
LITERT = """I0000 litert_lm_lib.cc:917] Choose backend: %(backend)s
I0000 litert_lm_lib.cc:1243] executor_settings: backend: %(BACKEND)s
max_tokens: 2048
I0000 litert_lm_lib.cc:582] BenchmarkInfo:
%(one)s
I0000 litert_lm_lib.cc:582] BenchmarkInfo:
%(one)s
I0000 litert_lm_lib.cc:835] Aggregated BenchmarkInfo (median of 2 iterations):
  Init Phases (1):
    - Init Total: 867.77 ms
--------------------------------------------------
  Time to first token: 0.47 s
--------------------------------------------------
    Prefill Turn 1:
      Prefill Speed: %(prompt).2f tokens/sec.
    Decode Turn 1:
      Decode Speed: %(reply).2f tokens/sec.
--------------------------------------------------
"""
LITERT_ONE = """  Init Phases (1):
    - Init Total: 867.77 ms
--------------------------------------------------
  Time to first token: 0.46 s
--------------------------------------------------
  Prefill Turns (Total 1 turns):
    Prefill Turn 1: Processed 1024 tokens in 459.920468ms duration.
      Prefill Speed: %(prompt).2f tokens/sec.
--------------------------------------------------
  Decode Turns (Total 1 turns):
    Decode Turn 1: Processed 256 tokens in 2.904481457s duration.
      Decode Speed: %(reply).2f tokens/sec.
--------------------------------------------------"""


# The phone's grep: the engine holds the same memory in every run. The real number would be that of a small process of this computer, and the
# bench looks for the newest process with the engine's name, which can belong to another test.
GREP = """#!/bin/sh
case "$*" in *VmRSS*) printf "VmRSS:\\t900000 kB\\nVmHWM:\\t900000 kB\\nCpus_allowed_list:\\t0-7\\n" ;; *) exec /usr/bin/grep "$@" ;; esac
"""


def bench_json(prompt, reply, rate, passes, gpu):
    return json.dumps([{"n_prompt": prompt, "n_gen": reply, "n_depth": 0 if prompt else 1024, "avg_ts": rate, "stddev_ts": 0,
                        "samples_ts": [rate] * passes, "devices": "GPUOpenCL" if gpu else "", "gpu_info": "",
                        "backends": "OpenCL" if gpu else "CPU", "n_gpu_layers": 99 if gpu else 0, "flash_attn": 0, "n_ubatch": 512}]) + "\n"


def selftest():
    """android/ddp/selftest.py as a module: its tools that stand in for a phone's own."""
    spec = importlib.util.spec_from_file_location("ddp_selftest", ROOT / "android/ddp/selftest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Shared(dict):
    """The server's threads write it while a test reads it, so a walk over it is a walk over a copy."""

    def __iter__(self):
        return iter(list(dict.keys(self)))

    def keys(self):
        return list(dict.keys(self))

    def values(self):
        return list(dict.values(self))

    def items(self):
        return list(dict.items(self))


class Fake:
    """The three services. folder = where the units, the engine builds and the fake gcloud lie."""

    def __init__(self, folder, serve=True):
        self.folder, self.lock = Path(folder), threading.RLock()
        self.objects, self.hub, self.uploads, self.fetched = Shared(), Shared(), {}, []
        self.model_sizes, self.model_hashes = {}, {}    # models the stand-in represents by their published metadata
        self.sessions, self.paid, self.calls = Shared(), [], []
        self.at_work = set()        # the sessions that have a phone and are not over
        self.ahead = 0              # seconds the clock of the cloud is ahead of this computer's
        self.jump = 3 * 3600        # so far it jumps when nothing is left but a job without a phone
        # part of a job's name -> "no phone", "error", "fail", "twice", seconds to take, or a function: the job is over once that is true
        self.behave = {}
        self.lose_answers = 0       # so many answers of "create a session" get lost on their way
        # what Device Run answers in place of its own: {"method", "part" of the session's name, "status" (None = the line
        # breaks), "times", "wait" = seconds the cloud's clock goes on, "words"}; the call itself has no effect
        self.instead = []
        self.service, self.rights = True, ["devicerun.sessions.create", "devicerun.sessions.get", "devicerun.sessions.delete"]
        self.overwrites = True      # may the account write over a file in the bucket, as roles/storage.objectUser lets it?
        self.hub_says = {}          # part of a model file's name -> the HTTP status the Hub answers with
        self.private = {}           # a repository of the Hub that is not public -> the token that opens it
        self.index = str(self.folder / "index.json")        # the published index; f"{url}/releases/index.json" = over the network
        self.bin, self.out, tools = self.folder / "bin", self.folder / "output", self.folder / "tools"
        for path in (self.bin, self.out, tools):
            path.mkdir(parents=True)
        whole = '#!/bin/sh\nexec /bin/sleep "$1"\n'      # not that test's tenth of a wait: each launch here begins in a second of its own
        for name, text in {**selftest().FAKE_DEVICE_TOOLS, "sleep": whole, "gcloud": "#!/bin/sh\necho made-up-token\n", "grep": GREP}.items():
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)
        self.tools, self.pins = tools, {"android_pins": {"litert-lm": "v0.21.0", "llama.cpp": "b13368"}, "litert-lm": {}, "llama.cpp": {}}
        for build, prompt, reply in (("v0.21.0", 401.25, 31.75), ("v0.21.0-pregpu", 2001.25, 81.75)):
            self.litert(build, prompt, reply)
        self.llama("b13368", 161.25, 61.25)
        self.llama("b13368-snapdragon", 701.25, 51.25)
        # the list of the bench has rows of ExecuTorch, which a dry run prices whether they are asked for or not: it needs the pin.
        # The build itself is not here until executorch() puts one.
        pins = Path(__file__).resolve().parents[2] / "android/engine-pins.json"
        self.pins["android_pins"]["executorch"] = json.loads(pins.read_text())["android_pins"]["executorch"]
        if not serve:       # a dry plan uses the builds alone
            return
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), type("Handler", (Handler,), {"fake": self}))
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # ------------------------------------------------------------ what the engines print
    def litert(self, build, prompt, reply, pinned=True):
        """A LiteRT-LM build of the bin folder with its speeds."""
        backend = "gpu" if build.endswith("-pregpu") else "cpu"
        values = {"prompt": prompt, "reply": reply, "backend": backend, "BACKEND": backend.upper()}
        (self.out / f"{build}.litert").write_text(LITERT % {**values, "one": LITERT_ONE % values})
        folder = self.bin / build
        folder.mkdir(exist_ok=True)
        for name in ("litert_lm_main", "litert_lm_advanced_main"):
            (folder / name).write_text(ENGINE % {"build": build})
        (folder / "libFake.so").write_text(build)
        if pinned:
            from pins_add import build_entry
            self.pins["litert-lm"][build] = build_entry(build, str(folder), requested=build.removesuffix("-pregpu"),
                                                        observed=build.removesuffix("-pregpu"), note="made up",
                                                        engine_version=build.removesuffix("-pregpu"))
        return folder

    def llama(self, build, prompt, reply, pinned=True, cpu=None):
        """A llama.cpp build of the bin folder; one that is not pinned has its entry beside its files, as a fetched one has. cpu = the
        score of its CPU part on this phone. The speeds of a build for Snapdragon are those of the GPU; on the CPU it has those of the
        general build of its release."""
        gpu = build.endswith("-snapdragon")
        for name in (build,) if gpu else (build, f"{build}-snapdragon"):
            end = "" if name == build else "-cpu"
            (self.out / f"{name}.prompt{end}").write_text(bench_json(1024, 0, prompt, 1, gpu))
            (self.out / f"{name}.reply{end}").write_text(bench_json(0, 256, reply, 2, gpu))
        folder, sha = self.bin / f"llama-{build}", {}
        for name in ("llama-cli", "llama-bench", "llama-server"):
            path = folder / ("bin" if gpu else "") / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(ENGINE % {"build": build})
            sha[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        library = folder / ("lib" if gpu else "") / "libllama.so"
        library.parent.mkdir(parents=True, exist_ok=True)
        library.write_text(build)
        if cpu:
            (library.parent / "libggml-cpu-one.so").write_text(f"{cpu}\n")
        entry = {"llama_cli_sha256": sha["llama-cli"], "llama_bench_sha256": sha["llama-bench"],
                 "llama_server_sha256": sha["llama-server"],
                 "so_files": {"libllama.so": hashlib.sha256(library.read_bytes()).hexdigest()}}
        if gpu:     # what the release's own start script passes, as the fetch script writes it
            entry["script_settings"] = {"threads": 6, "GGML_HEXAGON_OPPOLL": None}
        if pinned:
            self.pins["llama.cpp"][build] = entry
        else:
            (folder / "pins-entry.json").write_text(json.dumps(entry))

    def executorch(self, build, prompt_ms, reply_ms):
        """An ExecuTorch build of the bin folder; its forced-count program takes so long for the 1,024 tokens and the 255 steps."""
        first = 2000 + prompt_ms
        (self.out / f"{build}.litert").write_text(EXECUTORCH % {"prompt": 1024000 / prompt_ms, "reply": 255000 / reply_ms, "first": first,
                                                                "end": first + reply_ms})
        path = self.bin / f"executorch-{build}" / "et_native_bench"
        path.parent.mkdir()
        # as the real program: its log names the threads it was asked for, on the error output
        path.write_text(ENGINE % {"build": build} + """for a in "$@"; do
  case $a in --cpu_threads=*) echo "Resetting threadpool with num threads = ${a#*=}." >&2 ;; esac
done
""")
        self.pins["android_pins"]["executorch"] = build
        self.pins["executorch"] = {build: {"et_native_bench_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}}

    # ------------------------------------------------------------ the services
    def now(self):
        return time.time() + self.ahead

    def storage(self, method, path, query, body, headers):
        bucket, _, rest = path.removeprefix("/upload").removeprefix("/storage/v1/b/").partition("/")
        if bucket not in ("made-up-bucket", "made-up-builds"):
            return 404, {"error": {"message": "The specified bucket does not exist."}}
        if rest == "iam/testPermissions":
            return 200, {"permissions": ["storage.objects.delete"]} if self.overwrites else {}
        if path.startswith("/upload"):
            name = query["name"]
            with self.lock:
                if name in self.objects and query.get("ifGenerationMatch") == "0":
                    return 412, {}
                if name in self.objects and not (self.overwrites and re.search(r"/page/(index\.html|digest\.txt|changes\.json)$", name)):
                    return 403, {"error": {"message": "no right to overwrite"}}         # three files are the newest ones, all others stay
                if query["uploadType"] == "media":
                    self.objects[name] = body
                    return 200, {"name": name}
                key = str(len(self.uploads))
                self.uploads[key] = {"name": name, "data": bytearray()}
            return 200, {}, {"Location": f"{self.url}/resumable/{key}"}
        if rest.startswith("o/"):
            name = unquote(rest[2:])
            data = self.objects.get(name)
            if data is None:
                return 404, {}
            if query.get("alt") != "media":
                return 200, {"size": str(self.model_sizes.get(name, len(data)))}
            self.fetched.append(name)
            return 200, data
        found, prefix = {"items": [], "prefixes": []}, query.get("prefix", "")
        for name in sorted(self.objects):
            if name.startswith(prefix):
                more = name[len(prefix):]
                if query.get("delimiter") and "/" in more:
                    folder = prefix + more.split("/")[0] + "/"
                    if folder not in found["prefixes"]:
                        found["prefixes"].append(folder)
                else:
                    found["items"].append({"name": name, "size": str(self.model_sizes.get(name, len(self.objects[name])))})
        return 200, found

    def resumable(self, key, body, headers):
        upload = self.uploads[key]
        first, last, size = map(int, re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers["Content-Range"]).groups())
        upload["data"][first:] = body
        if last + 1 < size:
            return 308, {}, {"Range": f"bytes=0-{last}"}
        with self.lock:
            if upload["name"] in self.objects:
                return 412, {}
            self.objects[upload["name"]] = bytes(upload["data"])
        return 200, {}

    def device_run(self, method, path, query, body):
        name = path.rsplit("/sessions", 1)[1].lstrip("/")
        if not self.service:
            return 403, {"error": {"message": "Device Run API has not been used in project 1 before or it is disabled.",
                                   "details": [{"reason": "SERVICE_DISABLED"}]}}
        for one in self.instead:
            if one["times"] and one["method"] == method and one["part"] in (name or query["sessionId"]):
                one["times"] -= 1
                self.ahead += one.get("wait", 0)
                return one["status"] and (one["status"], {"error": {"message": one.get("words", "made up")}})
        if method == "POST" and not name:
            with self.lock:
                key = query["sessionId"]
                if not re.fullmatch(r"[a-z][a-z0-9-]{2,61}[a-z0-9]", key):
                    return 400, {"error": {"message": f"not a session id: {key}"}}
                old = self.sessions.get(key)
                if old:
                    return (200, old["doc"]) if old["request"] == query["requestId"] else (409, {"error": {"message": "exists"}})
                doc = {"name": path.split("/v1alpha/")[1] + "/" + key, "sessionConfig": json.loads(body)["sessionConfig"],
                       "sessionReport": {"status": {"statusType": "PENDING"}, "jobReports": []}}
                self.sessions[key] = {"doc": doc, "request": query["requestId"], "cancel": threading.Event(), "looks": 0}
                self.paid.append(key)
                self.at_work.add(key)
            threading.Thread(target=self.unit, args=(key,), daemon=True).start()
            if self.lose_answers:
                self.lose_answers -= 1
                return None
            return 200, doc
        key, _, verb = name.partition(":")
        if key not in self.sessions:
            return 404, {"error": {"message": "no such session"}}
        if verb == "cancel":
            self.sessions[key]["cancel"].set()
            return 200, {}
        self.sessions[key]["looks"] += 1
        return 200, self.sessions[key]["doc"]

    def unit(self, key):
        """One session: its job on a phone of its own."""
        session = self.sessions[key]
        report, job = session["doc"]["sessionReport"], session["doc"]["sessionConfig"]["jobConfigs"][0]
        way = next((w for part, w in self.behave.items() if part in job["displayName"]), None)

        def over(result, seconds, words=""):
            execution.update(status={"statusType": "DONE"}, result={"resultType": result, **(
                {"cause": {"summary": {"message": words}}} if words else {})}, endTime=stamp(self.now()))
            if seconds:
                execution["billingReport"] = report["billingReport"] = {"physicalDeviceDuration": f"{seconds}s"}
            report["jobReports"][0].update(status={"statusType": "DONE"}, result=execution["result"], executionReports=[execution])
            report.update(status={"statusType": "DONE"}, result={"resultType": result})
            self.at_work.discard(key)
        # as the platform does it: RUNNING from the start, and the phone's own report only at the end
        execution = {"id": "e1", "displayName": "execution-000"}
        report["status"] = {"statusType": "RUNNING"}
        report["jobReports"] = [{"id": "j1", "displayName": job["displayName"], "status": {"statusType": "RUNNING"}}]
        if way == "no phone":
            self.at_work.discard(key)
            jump = self.jump
            while not session["cancel"].wait(0.05):
                if jump and session["looks"] > 2 and not self.at_work:       # the others are over: the next look comes hours later
                    self.ahead, jump = self.ahead + jump, 0
            return over("CANCELLED", 0)
        if way == "error":
            return over("ERROR", 0, "the phone could not be reached")
        execution["startTime"] = stamp(self.now())
        if isinstance(way, (int, float)) and session["cancel"].wait(way):
            return over("CANCELLED", 60)
        while callable(way) and not way():
            if session["cancel"].wait(0.05):
                return over("CANCELLED", 60)
        if way == "fail":
            return over("FAILED", 120, "the program did not start")
        self.phone(key, job)
        return over("PASSED", MINUTES * 60)

    def phone(self, key, job):
        """The job's files, its script and what it leaves, in a folder that stands for the phone."""
        home, config = self.folder / "units" / key, job["allocationConfig"]["deviceConfigs"][0]
        binary = job["action"]["androidNativeBinary"]

        def data(one):
            return self.objects[one["gcsInputFile"]["path"].split("/", 3)[3]]
        push = [(f["destinationPath"], data(f["sourceFile"])) for f in config["actions"][0]["androidPushFiles"]["fileConfigs"]]
        assert len(push) <= 50 and len(binary["args"]) <= 64 and all(len(a) <= 1024 for a in binary["args"])
        for target, content in push:
            path = Path(target.replace(DEV_DIR, str(home), 1))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.replace(DEV_DIR.encode(), str(home).encode()) if path.name == "turns.sh" else content)
        script, clocks = home / "job.sh", home / "cpufreq"         # clocks of its own: this computer's may stand below their maximum
        script.write_bytes(data(binary["androidNativeBinary"]).replace(b"/sys/devices/system/cpu/cpufreq", str(clocks).encode()))
        (clocks / "policy0").mkdir(parents=True)
        for name, text in (("cpuinfo_max_freq", "3000000"), ("scaling_max_freq", "3000000"), ("related_cpus", "0 1 2 3 4 5 6 7")):
            (clocks / "policy0" / name).write_text(text + "\n")
        model, product, soc = PHONES[config["requirement"]["deviceId"]]
        tools = home / "tools"
        shutil.copytree(self.tools, tools)
        text = (tools / "getprop").read_text().replace("Pixel 8a", model).replace("echo akita", f"echo {product}").replace("Tensor G3", soc)
        (tools / "getprop").write_text(text)
        if self.ahead:      # the phone's clock stands with the cloud's: runs of two weeks are of two nights
            shift = round(self.ahead)
            (tools / "date").write_text(f'#!/bin/sh\n/bin/date -d "+{shift} seconds" "$@" 2> /dev/null || exec /bin/date -v +{shift}S "$@"\n')
            (tools / "date").chmod(0o755)
        env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "FAKE_OUTPUT": str(self.out)}
        subprocess.run(["sh", str(script)] + [a.replace(DEV_DIR, str(home)) for a in binary["args"]], env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=240)
        base = f"automation/sessions/{key}/{job['displayName']}/execution-000/artifacts{DEV_DIR}/ddp-out"
        for path in (home / "ddp-out").rglob("*"):
            if path.is_file():
                content = path.read_bytes().replace(str(home).encode(), DEV_DIR.encode())
                if path.name == "provenance.txt":
                    for placeholder, published in self.model_hashes.items():
                        content = content.replace(placeholder, published)
                self.objects[f"{base}/{path.relative_to(home / 'ddp-out')}"] = content
        shutil.rmtree(home)

    def cached_model(self, name, info):
        """Simulate a cached file and what the fake phone reports for it, without allocating its bytes."""
        data = f"stand-in for {name}".encode()
        self.objects[name] = data
        self.model_sizes[name] = info["bytes"]
        self.model_hashes[hashlib.sha256(data).hexdigest().encode()] = info["sha256"].encode()

    def model(self, repo, file, content):
        """A model file on the Hub -> its entry for <list>.files.json."""
        self.hub[f"{repo}/{file}"] = content
        return {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content), "revision": "main"}

    def hugging_face(self, path, token):
        """What a repository holds, or one of its files. A file of a repository that is not public lies on another host, which must not see
        the token."""
        if path.startswith("/other-host/"):
            return (400, {}) if token else (200, self.hub[path.removeprefix("/other-host/")])
        found = re.fullmatch(r"/([^/]+/[^/]+)/resolve/([^/]+)/(.+)", path)
        repo = found[1] if found else path.removeprefix("/api/models/")
        if repo in self.private and token != f"Bearer {self.private[repo]}":
            return 401, {}
        name = f"{repo}/{found[3]}" if found else None
        name = commit if found and (commit := f"{name}@{found[2]}") in self.hub else name    # what the file was at that commit
        if name in self.hub:
            return (302, b"", {"Location": f"{self.url}/other-host/{name}"}) if repo in self.private else (200, self.hub[name])
        holds = {name.removeprefix(f"{repo}/"): data for name, data in self.hub.items() if name.startswith(f"{repo}/") and "@" not in name}
        if found or not holds:
            return 404, {}
        return 200, {"sha": "main", "siblings": [
            {"rfilename": name, "lfs": {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}} for name, data in holds.items()]}

    # ------------------------------------------------------------ the command
    def start(self, settings, *arguments, cwd=None, **more):
        """./bench cloud-week as a process of its own, started in cwd (else in the folder of the services), with more variables."""
        pins = self.folder / "pins.json"
        pins.write_text(json.dumps(self.pins))
        own = self.folder / "own-index.json"
        own.write_text(json.dumps(index_at(json.loads((ROOT / "releases/index.json").read_text()), self.pins["android_pins"])))
        env = {**os.environ, "PATH": f"{self.tools}:{os.environ['PATH']}", "FAKE_CLOUD": self.url, "FAKE_PINS": str(pins), "FAKE_OWN_INDEX": str(own),
               "BENCH_STORAGE_ENDPOINT": self.url, "BENCH_DEVICERUN_ENDPOINT": f"{self.url}/v1alpha", "BENCH_PROJECTS_ENDPOINT": f"{self.url}/v1",
               "BENCH_HUB_ENDPOINT": self.url, "BENCH_RELEASES_INDEX": self.index,
               "BENCH_ANDROID_BIN_DIR": str(self.bin), "PYTHONUNBUFFERED": "1", **more}
        return subprocess.Popen([sys.executable, __file__, "week", "--settings", str(settings), *arguments], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=cwd or self.folder)

    def week(self, settings, *arguments):
        """(exit code, everything it printed)"""
        process = self.start(settings, *arguments)
        text = process.communicate(timeout=280)[0]
        return process.returncode, text


def index_at(index, pinned):
    """The index of releases that a checkout with these pins holds: the repository's own names newer ones from the day they come out."""
    from version_trigger import version_key
    newer = lambda runtime, tag: version_key(runtime, tag) > version_key(runtime, pinned[runtime])      # noqa: E731
    index["latest"] = {platform: {tag: b for tag, b in builds.items() if not newer("litert-lm", tag)} for platform, builds in index["latest"].items()}
    if newer("llama.cpp", index["upstream"]["llama.cpp"]):
        index["upstream"]["llama.cpp"] = pinned["llama.cpp"]
    return index


def stamp(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do(self):
        fake, parts = self.fake, urlsplit(self.path)
        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size)
        if len(body) < size:            # the sender was killed in the middle: a bucket keeps no half object
            self.close_connection = True
            return
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        fake.calls.append((self.command, parts.path))
        if parts.path.startswith(("/storage", "/upload")):
            answer = fake.storage(self.command, parts.path, query, body, self.headers)
        elif parts.path.startswith("/resumable/"):
            answer = fake.resumable(parts.path.rsplit("/", 1)[1], body, self.headers)
        elif parts.path.startswith("/v1alpha/"):
            answer = fake.device_run(self.command, parts.path, query, body)
        elif parts.path == "/releases/index.json":
            answer = (status, {}) if (status := fake.hub_says.get("index.json")) else (200, (fake.folder / "index.json").read_bytes())
        elif parts.path.startswith("/matrices/"):           # the lists of the newest main
            path = fake.folder / parts.path[1:]
            answer = (200, path.read_bytes()) if path.is_file() else (fake.hub_says.get(path.name, 404), {})
        elif parts.path.endswith(":testIamPermissions"):
            answer = 200, {"permissions": [right for right in json.loads(body)["permissions"] if right in fake.rights]}
        else:
            answer = fake.hugging_face(unquote(parts.path), self.headers.get("Authorization"))
            answer = next(((status, {}) for part, status in fake.hub_says.items() if part in parts.path), answer)
        if answer is None:              # the line breaks before the answer is there
            self.close_connection = True
            return
        status, content, more = (*answer, {})[:3]
        data = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response_only(status)
        self.send_header("Date", format_datetime(datetime.datetime.fromtimestamp(fake.now(), datetime.timezone.utc), usegmt=True))
        for key, value in {**more, "Content-Length": str(len(data))}.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do

    def log_message(self, *_):
        pass


def run_week(arguments):
    """The command with short waits and the made-up builds."""
    import cloud
    import files
    import release
    import run_cell
    import run_ddp
    import settings
    import short_waits
    import side_build_fetch
    import week
    cloud.POLL_S = 0.2
    if os.environ.get("FAKE_OWN_INDEX"):
        side_build_fetch.INDEX = Path(os.environ["FAKE_OWN_INDEX"])
    short_waits.shorten(run_ddp, release, files, cloud, week, waits=(0.05, 0.05, 0.1))
    if os.environ.get("FAKE_OWN_LIST"):         # the list of the test counts as one of this repository
        release.ours = lambda path: True
    real = run_cell.load_pins
    os.environ["BENCH_TEST_PINS"] = os.environ["FAKE_PINS"]
    run_cell.load_pins = lambda serial=None: real("FAKESELF")
    return week.main(arguments)


if __name__ == "__main__":
    if sys.argv[1:2] != ["week"]:
        sys.exit(__doc__)
    sys.exit(run_week(sys.argv[2:]))
