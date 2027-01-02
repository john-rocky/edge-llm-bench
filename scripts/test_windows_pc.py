"""./bench setup windows and ./bench compare on a Windows PC, with stand-ins for everything Windows.

No network, no Windows and no engine: archives made here, a stand-in llama-server and LiteRT-LM package (Python scripts
that print the engines' own lines), stand-in reads of the PC. pc_state.ps1 runs where PowerShell 7 is installed, with
stand-ins for the calls that ask Windows; bench.cmd is read, and runs where cmd.exe is.
"""
import collections
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import statistics
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from urllib.error import URLError
import zipfile

import answer_check
import bench_setup
import compare
import compare_starts
import doctor
import pin_bump
import program_names
import prompt_clock
import run_linux_cpu
import run_windows_pc as pc
import windows_engines as engines
import windows_pc

REPO = Path(__file__).resolve().parents[1]
NVIDIA, INTEL = "NVIDIA GeForce RTX 5080 Laptop GPU", "Intel(R) Graphics"
FACTS = {"model": "Maker 16", "os": "Microsoft Windows 11 Home 25H2, build 10.0.26200.1", "cpu": "Intel(R) Core(TM) Ultra 9",
         "cores": 16, "logicalProcessors": 16, "memoryBytes": 32 * 2**30,
         "gpus": [{"name": INTEL, "driver": "32.0.101.8724"}, {"name": NVIDIA, "driver": "32.0.15.9174"}],
         "power": {"source": "plugged in", "batteryLevel": 94, "planId": "381b4222-f694-41f0-9685-ff5bb260df2e",
                   "plan": "\u30d0\u30e9\u30f3\u30b9", "modeId": "ded574b5-45a0-4f42-8737-46345c09c238"}}
QUIET = {"cpuPercent": 3.0, "gpuPercent": 1.0, "programs": [], "freeMemoryBytes": 20 * 2**30}
BUSY = {"cpuPercent": 61.0, "gpuPercent": 4.0, "programs": [{"name": "Teams", "percent": 40.0}], "freeMemoryBytes": 2**30}
ANSWER = """1. On-device AI answers without the cloud or a network. A traveller can ask for a word in a tunnel or on a plane.
2. Private notes stay where they were typed. No company server ever stores the draft of a diary.
3. The camera can describe a room to a blind person at once. Waiting for an upload would make that useless.
4. A hearing aid app can filter speech in milliseconds. Round trips over radio are far slower.
5. Nobody pays per request. Students in a village school may practise all evening for free.
6. Medical photos never leave the clinic. That alone satisfies many hospital rules."""

# The lines are the ones b13368 prints on Windows (with -lv 4) and in its --list-devices.
SERVER = '''
import http.server, json, os, sys
args, name = sys.argv[1:], os.path.basename(os.path.dirname(os.path.abspath(__file__)))
devices = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "devices.json")))
if args == ["--version"]:
    print("version: 0.0.1 (build 13368, commit abcdef123)")
    sys.exit(0)
if args == ["--list-devices"]:
    print("Available devices:")
    for id, name in devices.items():
        print(f"  {id}: {name} (16302 MiB, 15045 MiB free)")
    sys.exit(0)
value = lambda flag: args[args.index(flag) + 1]
assert value("--spec-type") == "none"
if os.environ.get("STAND_IN_CRASH") == value("--device"):
    print("error: failed to allocate buffer")
    sys.exit(1)
assert os.path.isfile(value("-m")) and os.sep not in value("-m"), value("-m")
assert not [k for k in os.environ if k.startswith(("LLAMA_ARG_", "GGML_", "OMP_", "PYTHON"))]
threads = [os.environ.get("STAND_IN_LLAMA_THREADS") or (value(flag) if flag in args else "16") for flag in ("-t", "-tb")]
print("0.01.142.073 I cmn  common_param: system_info: n_threads = %s (n_threads_batch = %s) / 16 | CPU : SSE3 = 1 |" % (*threads,))
device, layers = value("--device"), value("-ngl")
print("0.01.096.622 I srv    load_model: initializing, n_slots = 1, n_ctx_slot = %s, kv_unified = 'false'" %
      os.environ.get("STAND_IN_CONTEXT", value("-c")))
if device != "none":
    print(f"0.01.276.919 I llama_prepare_model_devices: using device {device} ({devices[device]}) (0000:01:00.0) - 15045 MiB free")
    print("0.01.389.433 I load_tensors: offloaded 29/29 layers to GPU")
    print(f"0.01.389.433 I load_tensors:        {device} model buffer size =   300.00 MiB")
sys.stdout.flush()
class Handler(http.server.BaseHTTPRequestHandler):
    asked = 0
    def reply(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        self.reply({"status": "ok"})
    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        short = json.loads(os.environ["STAND_IN_SHORT_CPU" if device == "none" else "STAND_IN_SHORT_GPU"])
        question = asked.get("messages", [{}])[-1].get("content")
        if question in short:
            assert (asked["temperature"], asked["max_tokens"], asked["chat_template_kwargs"]) == (0, 1024, {"enable_thinking": False})
            return self.reply({"choices": [{"message": {"content": short[question]}, "finish_reason": "stop"}]})
        native = self.path == "/completion"
        # the first request is slow, and the later ones are 1 % below, at or 1 % above the speed in the three starts
        speed = (100.0 if device == "none" else 400.0) * float(os.environ["STAND_IN_SPEED"]) * (
            [0.5, 1, float(os.environ.get("STAND_IN_THIRD", "1")), 1][Handler.asked])
        Handler.asked += 1
        self.reply({"timings": {"cache_n": 0, "prompt_n": 1024 if native else 1355, "predicted_n": 256,
                                "prompt_per_second": speed * 10, "predicted_per_second": speed},
                    "choices": [{"message": {"content": os.environ.get("STAND_IN_ANSWER", "")}}]})
    def log_message(self, *_):
        pass
http.server.HTTPServer(("127.0.0.1", int(value("--port"))), Handler).serve_forever()
'''
# The delegate line's form is the one of the package's stored console (android/bench/testdata/litert-lm); the adapter's
# is the one LiteRT-LM v0.21.0 prints on Windows.
PACKAGE = '''
import dataclasses, enum, json, os, sys, time, types
@dataclasses.dataclass
class SamplerConfig:
    top_k: int = None
    temperature: float = None
class LogSeverity(enum.IntEnum):
    VERBOSE = 0
    INFO = 2
def set_min_log_severity(level):
    pass
class SpeculativeDecodingMode(enum.Enum):
    AUTO = 0
    OFF = 1
@dataclasses.dataclass
class SpeculativeDecodingConfig:
    mode: SpeculativeDecodingMode = SpeculativeDecodingMode.AUTO
class interfaces:
    @dataclasses.dataclass
    class CPU:
        thread_count: int = None
    @dataclasses.dataclass
    class GPU:
        pass
@dataclasses.dataclass
class Info:
    time_to_first_token_in_second: float
    last_prefill_token_count: int
    last_prefill_tokens_per_second: float
    last_decode_token_count: int
    last_decode_tokens_per_second: float
    init_time_in_second: float
    init_to_first_token_time_in_second: float
class Started:
    def __init__(self, model, backend, max_num_tokens, cache_dir, speculative_decoding_config):
        assert speculative_decoding_config.mode is SpeculativeDecodingMode.OFF
        assert os.path.isfile(model) and os.sep not in model and max_num_tokens == int(os.environ.get("STAND_IN_ASKED", 2048))
        self.gpu, self.runs = isinstance(backend, interfaces.GPU), 0
        if self.gpu:
            assert cache_dir == ":nocache"
        else:
            assert os.path.isabs(cache_dir) and cache_dir != os.getcwd()
            path = os.path.join(cache_dir, f"{model}_{int(os.stat(model).st_mtime)}_{os.stat(model).st_size}.xnnpack_cache")
            if os.path.exists(path):
                print(f"VERBOSE: XNNPack weight cache loaded from '{path}'.", file=sys.stderr)
            else:
                with open(path, "wb") as cache:
                    cache.write(b"weights")
                print(f"VERBOSE: XNNPack weight cache build for '{path}' started.", file=sys.stderr)
        assert self.gpu or backend.thread_count == int(os.environ["STAND_IN_THREADS"])
        if "STAND_IN_NAMES_NO_CONTEXT" not in os.environ:
            print("INFO: [magic_number_utils.cc:124]   config[0]: magic_number=32771, target_number="
                  f"{os.environ.get('STAND_IN_CONTEXT', max_num_tokens)}, signature_prefix=null", file=sys.stderr)
        delegate = "TfLiteXNNPackDelegate"
        if self.gpu:
            delegate = "LITERT_WEBGPU"
            print("I0000 00:00:1.2 1 environment.cc:559] Selected adapter: " + os.environ["STAND_IN_ADAPTER"], file=sys.stderr)
        for n, name in enumerate(("prefill_128", "decode")):
            if not self.gpu:
                print(f"VERBOSE: Replacing {os.environ.get('STAND_IN_TAKEN', '1921 out of 2091')} node(s) with delegate (YNNPackDelegate) node, yielding 284 "
                      f"partitions for subgraph {n} ({name}).", file=sys.stderr, flush=True)
            rest = os.environ.get("STAND_IN_TAKEN_GPU", "406 out of 406") if self.gpu else "113 out of 312"
            print(f"VERBOSE: Replacing {rest} node(s) with delegate ({delegate}) node, yielding 1 partitions "
                  f"for subgraph {n} ({name}).", file=sys.stderr, flush=True)
        self.opened = time.perf_counter()
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def first_token(self, prompt, step):
        """The engine opened in 2 s, and counts from there to the first token of this run."""
        return 2.0, 2 + time.perf_counter() - self.opened + prompt + step
    def next_speed(self):
        self.runs += 1
        sys.stderr.write("a log line without its end ")
        sys.stderr.flush()
        return (500.0 if self.gpu else 50.0) * (0.5 if self.runs == 1 else float(os.environ["STAND_IN_SPEED"]))
class Benchmark(Started):
    def __init__(self, model, prefill_tokens, decode_tokens, prompt=None, **rest):
        assert (prefill_tokens, decode_tokens) == (1024, 256)
        super().__init__(model, **rest)
    def _get_or_create_engine(self): self.opened = time.perf_counter()
    def run(self):
        assert self.opened
        speed = self.next_speed()
        return Info(1024 / (speed * 10) + 1 / speed, 1024, speed * 10, 256, speed, *self.first_token(1024 / (speed * 10), 1 / speed))
class Engine(Started):
    def __init__(self, model, enable_benchmark, **rest):
        assert enable_benchmark
        super().__init__(model, **rest)
    def create_conversation(self, max_output_tokens, extra_context, sampler_config=None):
        if sampler_config:
            assert (sampler_config, max_output_tokens, extra_context) == (SamplerConfig(1, 0.0), 1024, {"enable_thinking": False})
            return Short(self)
        # the text prompt gets no sampler: the model file has its own
        assert (max_output_tokens, extra_context) == (256, None)
        return ChatRun(self, self.next_speed())
class ChatRun:
    _ptr = "chat"
    def __init__(self, engine, speed):
        self._lib, self.speed, self.engine = self, speed, engine
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def send_message(self, prompt):
        assert len(prompt) > 4000
        self.total_init, self.first = self.engine.first_token(1355 / (self.speed * 8), 1 / self.speed)
        return types.SimpleNamespace(channels={}, contents=os.environ["STAND_IN_ANSWER"])
    def litert_lm_benchmark_info_delete(self, info): pass
class Short(ChatRun):
    total_init = first = 0.0
    def __init__(self, engine):
        super().__init__(engine, 100.0)
        self.answers = json.loads(os.environ["STAND_IN_SHORT_GPU" if engine.gpu else "STAND_IN_SHORT_CPU"])
    def send_message(self, question): return types.SimpleNamespace(channels={}, contents=self.answers[question])
'''
PACKAGE_FFI = '''
import os
def create_checked(chat, name, pointer):
    assert (name, pointer) == ("litert_lm_conversation_get_benchmark_info", "chat")
    return chat
def get_checked(chat, name, kind, info, *turn):
    """A prompt of 1355 tokens, then a turn of 2 tokens after the reply, as some engine builds report it."""
    found = {"time_to_first_token": 1355 / (chat.speed * 8) + 1 / chat.speed, "total_init_time_in_second": chat.total_init,
             "init_to_first_token_time_in_second": chat.first, "num_prefill_turns": 2, "num_decode_turns": 1,
             "prefill_token_count_at": [int(os.environ.get("STAND_IN_PROMPT_TOKENS", 1355)), 2], "prefill_tokens_per_sec_at": [chat.speed * 8, 20.0],
             "decode_token_count_at": [int(os.environ.get("STAND_IN_SHORT_TOKENS", 256)) if hasattr(chat, "answers") else 256], "decode_tokens_per_sec_at": [chat.speed]}
    found = found[name.removeprefix("litert_lm_benchmark_info_get_")]
    return found[turn[0]] if turn else found
'''


def stand_in_engines(folder, cuda=True):
    """{name: Engine} with the stand-ins, in a folder whose name has a space and letters beyond ASCII."""
    made = {}
    for name, engine in engines.engines(REPO).items():
        if name == engines.LLAMA_CUDA and not cuda:
            continue
        engine = engine._replace(folder=folder / "\u958b\u767a \u7528" / name)
        engine.folder.mkdir(parents=True)
        if name == engines.LITERT:
            package, info = engine.folder / "litert_lm", engine.folder / f"litert_lm_api-{engine.tag[1:]}.dist-info"
            package.mkdir()
            info.mkdir()
            (package / "__init__.py").write_text(PACKAGE)
            (package / "_ffi.py").write_text(PACKAGE_FFI)
            (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: litert-lm-api\nVersion: {engine.tag[1:]}\n")
        else:
            gpus = {engines.LLAMA_CUDA: {"CUDA0": NVIDIA}, engines.LLAMA_VULKAN: {"Vulkan0": NVIDIA, "Vulkan1": INTEL}}
            (engine.folder / "devices.json").write_text(json.dumps(gpus.get(name, {})))
            (engine.folder / "llama-server.exe").write_text(SERVER)
        engines.write_list(engine.folder, {
            path.relative_to(engine.folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in engine.folder.rglob("*") if path.is_file()})
        made[name] = engine
    return made


def python_server(engine, *arguments):
    """windows_engines.llama_server over the stand-ins: the same file, which is a Python script here."""
    return [sys.executable, engine.folder / "llama-server.exe", *arguments]


def quiet(function, *args, **kwargs):
    """(what it returned, what it printed)"""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        value = function(*args, **kwargs)
    return value, out.getvalue()


class Temporary(unittest.TestCase):
    def setUp(self):
        log = patch.object(program_names, "_log", None)    # a comparison names a folder of its own
        log.start()
        self.addCleanup(log.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name).resolve()

    def use(self, *args, **kwargs):
        patcher = patch.object(*args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def environment(self, **values):
        patcher = patch.dict(os.environ, values)
        self.addCleanup(patcher.stop)
        patcher.start()


class MatrixWorker(Temporary):
    def test_package_options_and_counters(self):
        import runpy
        from unittest.mock import MagicMock
        script = REPO / "windows/litertlm_package_windows.py"
        with patch.object(sys, "path", sys.path.copy()):
            worker = runpy.run_path(str(script))
        lm = MagicMock()
        names = ("OFF", "ON", "ADAPTIVE")
        lm.SpeculativeDecodingMode = {name: types.SimpleNamespace(name=name) for name in names}
        engine = lm.Engine.return_value
        talk = engine.create_conversation.return_value.__enter__.return_value
        stats = dict(mtp_num_draft_tokens=72, mtp_num_accepted_tokens=40, mtp_rounds=24, mtp_emitted_tokens=64)
        talk.send_message_stream.return_value = [types.SimpleNamespace(channels={}, executor_stats=types.SimpleNamespace(metrics=stats))]
        for name in names:
            args = [str(script), "--model", "a.litertlm", "--chat", str(script), "--backend=gpu", "--context", "2048",
                    "--passes", "1", "--drafter=" + name.lower()]
            with patch.dict(sys.modules, litert_lm=lm), patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()) as out, \
                    patch.dict(worker["main"].__globals__, sha256=lambda p: "a" * 64, chat_times=lambda *a: dict(last_decode_token_count=1)):
                worker["main"]()
            lm.SpeculativeDecodingConfig.assert_called_with(mode=lm.SpeculativeDecodingMode[name])
            self.assertIs(lm.Engine.call_args.kwargs["speculative_decoding_config"], lm.SpeculativeDecodingConfig.return_value)
            self.assertEqual(engine.create_conversation.call_args.kwargs["extra_context"], {"enable_thinking": False})
            self.assertEqual(lm.SamplerConfig.call_args.kwargs["top_k"], 1)
            run = json.loads(out.getvalue().split("LITERTLM_RUN ")[1])
            self.assertEqual(run["engineSettings"]["speculative_decoding_config.mode"], name)
            self.assertEqual({key: run[key] for key in stats}, stats)

    def test_job_hashes_both_files(self):
        job = (REPO / "windows/run_job.ps1").read_text()
        commands = job[job.index("    $modelSha = [ordered]"):job.index("    $words = @($Launch.args")]
        self.assertIn("Get-ModelShas $Launch.drafterFile", commands)
        shell = shutil.which("powershell.exe") or shutil.which("pwsh")
        if not shell:
            self.skipTest("no PowerShell here")
        script = self.temp / "hashes.ps1"
        script.write_text("$ErrorActionPreference = 'Stop'\n"
                          "function Get-ModelShas($Name) { return @{ $Name = 'read' } }\n"
                          "$Launch = @{ args = @('-m','{model:m.gguf}','-md','{model:h.gguf}'); drafterFile = 'h.gguf' }\n"
                          + commands + "\n$modelSha | ConvertTo-Json -Compress\n")
        got = subprocess.check_output([shell, "-NoProfile", "-NonInteractive", "-File", str(script)], text=True)
        self.assertEqual(json.loads(got), {"m.gguf": "read", "h.gguf": "read"})


class PinTest(unittest.TestCase):
    def test_the_pin_file_names_every_engine(self):
        found = engines.engines(REPO)
        self.assertEqual(set(found), {engines.LITERT, *engines.FLAVORS})
        for engine in found.values():
            for asset in engine.assets:
                self.assertRegex(asset["sha256"], "^[0-9a-f]{64}$")
                self.assertGreater(asset["size"], 1 << 20)
                self.assertTrue(asset["url"].endswith("/" + asset["artifact"]))
            self.assertIn(engine.tag, engine.folder.name)
        self.assertEqual([len(found[name].assets) for name in engines.FLAVORS], [1, 1, 2])
        self.assertIn(f"-{found[engines.LITERT].tag[1:]}-py3-none-win_amd64.whl", found[engines.LITERT].assets[0]["url"])

    @unittest.skipIf(os.name == "nt", "run_windows_matrix.py runs on the computer that drives the PC")
    def test_the_records_of_the_other_windows_route_keep_their_pins(self):
        import run_windows_matrix
        self.assertNotIn("artifact", next(iter(run_windows_matrix.load_litert_pins().values())))
        self.assertEqual(run_windows_matrix.default_llama_tag(), engines.engines(REPO)[engines.LLAMA_CPU].tag)


class SetupTest(Temporary):
    """setup windows on a stand-in checkout whose pin file names archives made here."""

    def setUp(self):
        super().setUp()
        self.root, self.files = self.temp / "\u5c71\u7530 \u592a\u90ce" / "edge-llm-bench", {}
        (self.root / "windows").mkdir(parents=True)
        llama = {}
        for flavor in engines.FLAVORS.values():
            llama[flavor] = {"tag": "b7", "flavor": flavor, **self.archive(f"llama-{flavor}.zip", {
                "llama-server.exe": flavor, "ggml.dll": "x"})}
        llama["cuda"]["cudart"] = self.archive("cudart.zip", {"cublas64_13.dll": "y"})
        wheel = self.archive("litert_lm_api-0.1.0-py3-none-win_amd64.whl", {
            "litert_lm/__init__.py": "", "litert_lm/vendors/a/LiteRtDispatch.dll": "z",
            "litert_lm_api-0.1.0.dist-info/METADATA": "Version: 0.1.0\n"})
        self.pins = {"windows_pins": {"llama.cpp": "b7", "litert-lm-package": "v0.1.0"}, "llama.cpp": llama,
                     "litert-lm-package": {"v0.1.0": {"tag": "v0.1.0", **wheel}}}
        self.write_pins()
        self.use(pin_bump, "urlopen", side_effect=lambda url, timeout: self.opened(url))
        self.use(bench_setup, "check_windows")
        self.smi = self.use(engines, "nvidia_smi", return_value=[(NVIDIA, "591.74", "12.0")])
        self.started = self.use(engines, "version", side_effect=lambda engine: engine.tag)
        self.use(engines, "devices", side_effect=lambda engine: [engines.Device("X0", NVIDIA, 16302, 15045)]
                 if engine.name == engines.LLAMA_CUDA else [])

    def write_pins(self):
        (self.root / "windows/engine-pins.json").write_text(json.dumps(self.pins))

    def archive(self, name, members):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as packed:
            for member, text in members.items():
                packed.writestr(member, text)
        self.files[name] = data.getvalue()
        return {"artifact": name, "url": f"https://example.test/{name}", "size": len(self.files[name]),
                "sha256": hashlib.sha256(self.files[name]).hexdigest()}

    def opened(self, url):
        response = io.BytesIO(self.files[url.rsplit("/", 1)[1]])
        response.headers = {}
        return response

    def setup(self):
        return quiet(bench_setup.setup_windows, self.root)[1]

    def folders(self):
        return sorted(path.name.split("-b7")[0].split("-v0")[0] for path in engines.folder_root(self.root).glob("[!.]*"))

    def test_everything_is_downloaded_once(self):
        said = self.setup()
        self.assertEqual(self.folders(), ["litert-lm", "llama.cpp-cpu", "llama.cpp-cuda", "llama.cpp-vulkan"])
        self.assertEqual(said.count("Downloading "), 5)
        self.assertIn("The programs start: LiteRT-LM v0.1.0, llama.cpp b7 (CPU), llama.cpp b7 (Vulkan), llama.cpp b7 (CUDA)",
                      said)
        self.assertIn(f"llama.cpp b7 (CUDA) finds {NVIDIA} (16302 MiB)", said)
        self.assertIn("llama.cpp b7 (Vulkan) finds no GPU here", said)
        self.assertTrue(said.endswith("Next, the model files: .\\bench.cmd compare Qwen/Qwen3-0.6B --set w4 --fetch\n"))
        cuda = engines.engines(self.root)[engines.LLAMA_CUDA].folder
        self.assertEqual({path.name for path in cuda.iterdir()},
                         {"llama-server.exe", "ggml.dll", "cublas64_13.dll", "BUNDLE.sha256"})
        self.assertFalse(list(engines.folder_root(self.root).glob(".setup-*")))
        again = self.setup()
        self.assertTrue(again.startswith("Already here, nothing downloaded.\n"), again)
        self.assertNotIn("Downloading", again)

    def test_no_nvidia_gpu_no_cuda_build(self):
        self.smi.return_value = []
        said = self.setup()
        self.assertEqual(self.folders(), ["litert-lm", "llama.cpp-cpu", "llama.cpp-vulkan"])
        self.assertNotIn("CUDA", said)

    def test_an_old_nvidia_driver_or_gpu_is_named(self):
        for row, why in (((NVIDIA, "566.14", "12.0"), "the NVIDIA driver is 566.14 and CUDA 13 needs 580 or newer"),
                         (("NVIDIA GeForce GTX 1080", "582.10", "6.1"), "CUDA 13 has no code for the NVIDIA GeForce GTX 1080")):
            with self.subTest(row=row):
                self.smi.return_value = [row]
                self.assertIn(f"The CUDA build of llama.cpp is left out: {why}. The Vulkan build runs", self.setup())
                self.assertNotIn("llama.cpp-cuda", self.folders())

    def test_a_file_that_differs_from_its_pin_is_not_unpacked(self):
        self.files["llama-vulkan.zip"] = self.files["llama-vulkan.zip"][:-1] + b"!"
        with self.assertRaisesRegex(bench_setup.Stop, r"llama-vulkan.zip: SHA-256 differs .*Run \.\\bench.cmd setup windows"):
            self.setup()
        self.assertEqual(self.folders(), ["litert-lm", "llama.cpp-cpu"])  # the complete ones stay
        self.files["llama-vulkan.zip"] = self.files["llama-cpu.zip"]
        self.pins["llama.cpp"]["vulkan"].update(size=len(self.files["llama-cpu.zip"]),
                                                sha256=hashlib.sha256(self.files["llama-cpu.zip"]).hexdigest())
        self.write_pins()
        self.assertEqual(self.setup().count("Downloading "), 3)

    def test_a_damaged_folder_is_named_and_left_alone(self):
        self.setup()
        folder = engines.engines(self.root)[engines.LLAMA_CPU].folder
        (folder / "ggml.dll").write_text("other")
        with self.assertRaisesRegex(bench_setup.Stop, r"is damaged \(ggml.dll\): delete that folder"):
            self.setup()

    def test_a_program_that_does_not_start_is_named(self):
        self.started.side_effect = ValueError("exit code 0xC0000135")
        with self.assertRaisesRegex(bench_setup.Stop, "LiteRT-LM v0.1.0 is in place and does not start: exit code 0xC0000135"):
            self.setup()

    def test_archive_members_stay_in_their_folder(self):
        for name in ("../x.dll", "/x.dll", "C:/x.dll", "a/../../x.dll"):
            with self.subTest(name=name):
                self.archive("bad.zip", {name: "x"})
                (self.temp / "bad.zip").write_bytes(self.files["bad.zip"])
                with self.assertRaisesRegex(ValueError, "unexpected member"):
                    engines.unpack_zip(self.temp / "bad.zip", self.temp / "to", {})

    def test_a_scanner_that_holds_a_new_file_is_waited_for(self):
        fresh, calls = types.SimpleNamespace(), []

        def rename(folder):
            calls.append(folder)
            if len(calls) < 3:
                raise PermissionError(13, "Access is denied")
        fresh.rename = rename
        with patch.object(bench_setup.time, "sleep") as pause:
            bench_setup.move_in(fresh, "there")
        self.assertEqual((len(calls), pause.call_count), (3, 2))


class DoctorTest(Temporary):
    def doctor(self, facts=FACTS, found=(engines.LITERT, engines.LLAMA_CPU, engines.LLAMA_VULKAN), damaged=None):
        titles = {name: engine for name, engine in engines.engines().items() if name in found}
        with patch.object(doctor, "_RESULTS", []), patch.object(sys, "argv", ["doctor.py"]), patch.object(sys, "platform", "win32"), \
                patch.object(doctor, "check_android"), patch.object(bench_setup, "check_windows"), \
                patch.object(windows_pc, "powershell", return_value=facts), patch.object(engines, "present", return_value=titles), \
                patch.object(bench_setup, "damaged", return_value=damaged):
            return quiet(doctor.main)

    def test_what_it_says_of_a_windows_pc(self):
        code, out = self.doctor()
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"  ok  this computer +Windows PC, Intel\(R\) Core\(TM\) Ultra 9; .*NVIDIA")
        self.assertRegex(out, r"  ok  programs +LiteRT-LM v\S+, llama\.cpp b\d+ \(CPU\), llama\.cpp b\d+ \(Vulkan\)\n")
        self.assertTrue(out.endswith("ready\nNext, a first comparison on this computer: .\\bench.cmd compare Qwen/Qwen3-0.6B --set w4 "
                                     "--fetch\n"), out)
        self.assertNotIn("./bench", out)
        self.assertNotIn("not a Mac", out)

    def test_programs_that_are_missing_or_damaged(self):
        code, out = self.doctor(found=())
        self.assertEqual(code, 0)
        self.assertRegex(out, r"warn  programs +not here yet — run \.\\bench\.cmd setup\n")
        self.assertTrue(out.endswith("Next, a first comparison on this computer: .\\bench.cmd setup\n"), out)
        code, out = self.doctor(damaged="ggml.dll")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"FAIL  programs .* is damaged \(ggml\.dll\)")
        self.assertNotIn("Next, ", out)


class CheckTest(Temporary):
    """What setup asks of the computer before a download."""

    def check(self, **found):
        values = {"arm64": False, "missing_runtime": None, **found}
        with patch.object(bench_setup.sys, "platform", "win32"), \
                patch.object(engines, "arm64", return_value=values["arm64"]), \
                patch.object(engines, "missing_runtime", return_value=values["missing_runtime"]), \
                patch.object(bench_setup.sys, "version_info", values.get("python", (3, 12))):
            bench_setup.check_windows(engines.SETUP)

    def test_a_pc_that_fits(self):
        self.check()

    def test_what_does_not_fit_is_one_line(self):
        for found, text in (({"arm64": True}, "Arm processor"), ({"python": (3, 10)}, "Python 3.11 or newer, 64-bit"),
                            ({"missing_runtime": "msvcp140.dll"}, r"Visual C\+\+ runtime .*msvcp140.dll.*vc_redist.x64.exe")):
            with self.subTest(found=found), self.assertRaisesRegex(bench_setup.Stop, text):
                self.check(**found)

    def test_setup_mac_on_a_pc_names_the_right_setup(self):
        with patch.object(bench_setup.sys, "platform", "win32"), \
                self.assertRaisesRegex(bench_setup.Stop, r"run \.\\bench\.cmd setup windows"):
            bench_setup.check_mac("")

    def test_the_runtime_is_looked_for_in_windows_itself(self):
        (self.temp / "System32").mkdir()
        self.environment(SystemRoot=str(self.temp))
        for name in engines.VC_RUNTIME:
            self.assertEqual(engines.missing_runtime(), name)
            (self.temp / "System32" / name).touch()
        self.assertIsNone(engines.missing_runtime())

    def test_a_certificate_no_one_can_check(self):
        error = ssl.SSLCertVerificationError(1, "x")
        error.verify_message = "unable to get local issuer certificate"
        with patch.object(bench_setup.sys, "platform", "win32"):
            line = bench_setup.network_reason(URLError(error), "a.zip", engines.SETUP)
        self.assertIn("unable to get local issuer certificate", line)
        self.assertNotIn("macOS", line)

    @unittest.skipIf(os.name == "nt", "the stand-in is a shell script")
    def test_nvidia_smi(self):
        tool = self.temp / "nvidia-smi"
        self.environment(PATH=str(self.temp))
        self.assertEqual(engines.nvidia_smi(), [])
        for script, found in ((f"echo '{NVIDIA}, 591.74, 12.0'", [(NVIDIA, "591.74", "12.0")]),
                              ("echo 'NVIDIA-SMI has failed'; exit 9", [])):
            tool.write_text(f"#!/bin/sh\n{script}\n")
            tool.chmod(0o755)
            self.assertEqual(engines.nvidia_smi(), found)
        self.assertIsNone(engines.cuda_refusal([(NVIDIA, "580.00", "7.5")]))


class EngineTest(Temporary):
    def test_versions_and_devices_come_from_the_programs(self):
        self.use(engines, "llama_server", side_effect=python_server)
        found = stand_in_engines(self.temp)
        for engine in found.values():
            self.assertEqual(engines.version(engine), engine.tag)
            self.assertIsNone(bench_setup.damaged(engine.folder))
        self.assertEqual([d.id for d in engines.devices(found[engines.LLAMA_VULKAN])], ["Vulkan0", "Vulkan1"])
        self.assertEqual(engines.devices(found[engines.LLAMA_CUDA]), [engines.Device("CUDA0", NVIDIA, 16302, 15045)])
        self.assertEqual(engines.devices(found[engines.LLAMA_CPU]), [])
        with self.assertRaisesRegex(ValueError, "it says 'b13368', not b1"):
            engines.version(found[engines.LLAMA_CPU]._replace(tag="b1"))

    def test_environment_has_no_setting_of_the_shell(self):
        found = stand_in_engines(self.temp)
        self.environment(LLAMA_ARG_THREADS="1", OMP_THREAD_LIMIT="1", GGML_VK_VISIBLE_DEVICES="3", PYTHONPATH="x",
                         PYTHONSTARTUP="y", KEPT="z")
        llama = engines.environment(found[engines.LLAMA_CPU])
        self.assertFalse([key for key in llama if key.startswith(("LLAMA_ARG_", "GGML_", "OMP_", "PYTHON"))])
        self.assertEqual(llama["KEPT"], "z")
        self.assertEqual(engines.environment(found[engines.LITERT])["PYTHONPATH"], str(found[engines.LITERT].folder))


class PcTest(Temporary):
    """What the report says of the PC."""

    def test_the_lines(self):
        self.assertEqual(windows_pc.describe(FACTS), [
            "PC: Maker 16", "Windows: Microsoft Windows 11 Home 25H2, build 10.0.26200.1",
            "CPU: Intel(R) Core(TM) Ultra 9 (16 cores)",
            f"GPU: {INTEL} (driver 32.0.101.8724), {NVIDIA} (driver 591.74)", "Memory: 32 GB",
            "Power: plugged in, battery 94 %; plan: Balanced; mode: Best performance"])
        self.assertEqual(windows_pc.warnings(FACTS), [])

    def test_nothing_was_read(self):
        lines = windows_pc.describe({})
        self.assertEqual(len(lines), 6)
        self.assertTrue(all("unknown" in line or "none found" in line for line in lines), lines)
        self.assertEqual((windows_pc.warnings({}), windows_pc.device({})["modelIdentifier"]), ([], "Windows PC"))

    def test_battery_and_power_saving_are_warned_about(self):
        power = dict(FACTS["power"], source="battery", modeId="961cc777-2547-4f9d-8174-7d86181b8a7a")
        battery, saving = windows_pc.warnings(dict(FACTS, power=power))
        self.assertIn("runs on its battery", battery)
        self.assertIn("Best power efficiency", saving)

    def test_windows_own_adapters_are_no_gpu(self):
        gpus = [{"name": "Microsoft Basic Display Adapter"}, {"name": "Microsoft Remote Display Adapter"}, {"name": None}]
        self.assertEqual(windows_pc.real_gpus({"gpus": gpus}), [])

    @unittest.skipIf(os.name == "nt", "the stand-in is a shell script")
    def test_a_silent_powershell_is_no_error(self):
        shell = self.temp / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self.environment(SystemRoot=str(self.temp))
        self.assertEqual(windows_pc.powershell("facts"), {})
        shell.parent.mkdir(parents=True)
        for script, found in (("echo running scripts is disabled", {}), ("echo '[]'", {}),
                              ("echo '{\"cpu\": \"\\u5c71\"}'", {"cpu": "\u5c71"})):
            shell.write_text(f"#!/bin/sh\n{script}\n")
            shell.chmod(0o755)
            self.assertEqual(windows_pc.powershell("facts"), found)

    def gate(self, *loads, seconds=180):
        clock = iter(range(0, 10_000, 30))
        reads = iter(loads)
        gate = windows_pc.QuietGate(read=lambda what: next(reads), seconds=seconds, sleep=lambda s: None,
                                    clock=lambda: next(clock))
        return gate, quiet(gate.wait)

    def test_a_start_waits_for_a_quiet_pc(self):
        gate, (load, said) = self.gate(BUSY, BUSY, QUIET)
        self.assertEqual((load["quiet"], said), (True, "  waiting: the PC is busy (processor 61 %, GPU 4 %; most by Teams)\n"))
        self.assertLess(gate.left, 180)

    def test_a_busy_pc_is_measured_after_the_wait_and_says_so(self):
        gate, (load, said) = self.gate(*[BUSY] * 9, seconds=60)
        self.assertEqual((load["quiet"], load["cpuPercent"]), (False, 61.0))
        self.assertIn("still busy (processor 61 %, GPU 4 %; most by Teams): this start runs, and the report will not count it",
                      said)

    def test_every_start_has_a_wait_of_its_own(self):
        reads = []
        gate, _ = self.gate(*[BUSY] * 9, seconds=50)
        self.assertEqual(gate.left, -10)  # a read and its pause take 30 s on this clock
        gate.read = lambda what: reads.append(what) or BUSY
        self.assertFalse(quiet(gate.wait)[0]["quiet"])
        self.assertEqual((len(reads), gate.left), (3, -20))  # this start waited too, less what the one before took too much
        gate.read = lambda what: QUIET
        quiet(gate.wait)
        quiet(gate.wait)
        self.assertEqual(gate.left, 80)  # what quiet starts did not need stays for the later ones

    def test_other_programs_that_only_cost_the_order(self):
        """On 16 threads half a core is 3.1 %. The first start waits for less, and runs all the same when that does not come."""
        some = dict(QUIET, cpuPercent=5.0, programs=[{"name": "Teams", "percent": 4.0}])

        def gate(*loads, patience=300, seconds=15):
            clock, reads = [0], iter(loads)

            def read(what):
                clock[0] += 3
                return next(reads)
            made = windows_pc.QuietGate(read=read, seconds=seconds, sleep=lambda s: clock.__setitem__(0, clock[0] + s), clock=lambda: clock[0])
            made.for_an_order(3.125, patience)
            return made, *quiet(made.wait), clock[0]
        made, load, said, took = gate(some, some, QUIET)
        self.assertEqual((load["cpuPercent"], load["quiet"], took, made.in_vain, made.left), (3.0, True, 19, False, 15))
        self.assertEqual(said, "  waiting: other programs take 5.0 % of the processor; most by Teams. From 3.1 % on the report may not say which "
                               "engine is faster. It waits 300 seconds for less, then it measures all the same.\n")
        made, load, said, took = gate(*[some] * 60)
        self.assertEqual((load["cpuPercent"], load["quiet"], made.in_vain, said.count("\n")), (5.0, True, True, 1))
        self.assertTrue(300 <= took < 310, took)
        made.for_an_order(3.125, 30)     # once in vain: no later start waits for it
        self.assertEqual((made.patience, quiet(made.wait)[1]), (0, ""))
        self.assertEqual(gate(some, patience=0)[2:], ("", 3))
        self.assertEqual([windows_pc.cores(5.0, FACTS), windows_pc.cores(None, FACTS), windows_pc.cores(5.0, {})], [0.8, None, None])

    def test_the_gpu_after_a_start(self):
        for percent, calm in ((2.0, True), (35.0, False), (None, None)):
            gate = windows_pc.QuietGate(read=lambda what: {"cpuPercent": 90.0, "gpuPercent": percent})
            self.assertEqual(gate.after(), {"quiet": calm, "gpuPercent": percent})

    def test_what_other_programs_did_during_a_run(self):
        for used, own, share, calm in ((800, 700, 10.0, True), (900, 600, 30.0, False), (500, 510, 0.0, True)):
            self.assertEqual(windows_pc.others((5000, 2000, 100), [6000, 2000 + used, 100 + own]),
                             {"quiet": calm, "othersCpuPercent": share})
        for reads in ((None, None), ((1, 1, 1), None), ((1, 1, 1), (1, 1, 1))):
            self.assertEqual(windows_pc.others(*reads), {"quiet": None, "othersCpuPercent": None})

    @unittest.skipUnless(os.name == "nt", "Windows' own counters")
    def test_windows_counts_the_time_of_a_process(self):
        own = windows_pc.processor_times()
        with subprocess.Popen([sys.executable, "-c", "sum(range(30_000_000))"]) as process:
            before = windows_pc.processor_times(process)
            process.wait()
            after = windows_pc.processor_times(process)
            self.assertGreater(after[2], before[2])
            self.assertLessEqual(windows_pc.others(before, after)["othersCpuPercent"], 100)
        sum(range(3_000_000))
        self.assertGreater(windows_pc.processor_times()[2], own[2])

    def test_when_a_start_is_no_measurement(self):
        wsl = {"quiet": False, "cpuPercent": 62.0, "gpuPercent": 0.0, "programs": [
            {"name": name} for name in ("vmmemWSL", "java", "System", "Memory Compression")]}
        self.assertEqual(windows_pc.busy({"hostBefore": wsl}),
                         "before it started (processor 62 %, GPU 0 %; most by WSL, java, Windows itself)")
        calm = {"quiet": True}
        self.assertEqual(windows_pc.busy({"hostBefore": calm, "hostDuring": {"quiet": False, "othersCpuPercent": 31.0}}),
                         "while it ran (other programs took 31 % of the processor)")
        self.assertEqual(windows_pc.busy({"hostBefore": calm, "hostAfter": {"quiet": False, "gpuPercent": 35.0}}),
                         "when it had ended (GPU 35 %)")
        self.assertIsNone(windows_pc.busy({"hostBefore": calm, "hostDuring": {"quiet": None}, "hostAfter": calm}))
        self.assertIsNone(windows_pc.busy({"hostBefore": calm, "hostDuring": None}))
        self.assertEqual(windows_pc.busy({"hostBefore": {"quiet": None}, "hostDuring": calm}), "")
        self.assertEqual(windows_pc.busy({"hostBefore": calm}), "")
        self.assertIsNone(windows_pc.busy({"hostBefore": {"quiet": None}, "hostDuring": {"quiet": None}}))

    def test_a_load_that_cannot_be_read_holds_nothing(self):
        self.assertIsNone(self.gate({})[1][0]["quiet"])

    @unittest.skipUnless(shutil.which("pwsh"), "no PowerShell 7 here")
    def test_the_script(self):
        """pc_state.ps1 under PowerShell 7, with stand-ins for what it asks of Windows."""
        script = self.temp / "run.ps1"
        script.write_text(STAND_IN_WINDOWS + f"& '{windows_pc.SCRIPT}' -Read facts\n"
                          f"& '{windows_pc.SCRIPT}' -Read load -Windows 2 -Seconds 0.2\n", encoding="utf-8")
        ran = subprocess.run(["pwsh", "-NoProfile", "-File", str(script)], capture_output=True, timeout=120)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        facts, load = map(json.loads, ran.stdout.decode("ascii").splitlines())
        self.assertEqual(windows_pc.describe(facts), [
            "PC: ASUSTeK PRIME X670", "Windows: Microsoft Windows 11 Home 25H2, build 10.0.26200.6899",
            "CPU: AMD Ryzen 9 (16 cores)", f"GPU: {NVIDIA} (driver 591.74), AMD Radeon(TM) Graphics (driver 32.0.1)",
            "Memory: 32 GB", "Power: battery, battery 55 %; plan: \u30d0\u30e9\u30f3\u30b9 \u6539; mode: Best power efficiency"])
        self.assertEqual(load["gpuPercent"], 12)
        self.assertGreaterEqual(load["cpuPercent"], 0)
        self.assertEqual(load["freeMemoryBytes"], 20000000 * 1024)
        self.assertIsInstance(load["programs"], list)


STAND_IN_WINDOWS = '''
function global:Get-CimInstance([string]$Class) {
    switch ($Class) {
        Win32_ComputerSystem { [pscustomobject]@{ Manufacturer = "ASUS"; Model = "System Product Name"; TotalPhysicalMemory = [uint64]34359738368 } }
        Win32_BaseBoard { [pscustomobject]@{ Manufacturer = "ASUSTeK"; Product = "PRIME X670" } }
        Win32_OperatingSystem { [pscustomobject]@{ Caption = "Microsoft Windows 11 Home "; Version = "10.0.26200"; FreePhysicalMemory = [uint64]20000000 } }
        Win32_Processor { [pscustomobject]@{ Name = "AMD Ryzen 9 "; NumberOfCores = 16 } }
        Win32_VideoController {
            [pscustomobject]@{ Name = "NVIDIA GeForce RTX 5080 Laptop GPU"; DriverVersion = "32.0.15.9174" }
            [pscustomobject]@{ Name = "AMD Radeon(TM) Graphics"; DriverVersion = "32.0.1" }
        }
        Win32_Battery { [pscustomobject]@{ BatteryStatus = 1; EstimatedChargeRemaining = 55 } }
        Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine {
            [pscustomobject]@{ UtilizationPercentage = [uint64]7 }; [pscustomobject]@{ UtilizationPercentage = [uint64]5 }
        }
    }
}
function global:powercfg { "\u96fb\u6e90\u8a2d\u5b9a\u306e GUID: 11111111-f694-41f0-9685-ff5bb260df2e  (\u30d0\u30e9\u30f3\u30b9 \u6539)" }
function global:Get-ItemProperty([string]$Path) {
    if ($Path -match "CurrentVersion$") { return [pscustomobject]@{ UBR = 6899; DisplayVersion = "25H2" } }
    [pscustomobject]@{ ActiveOverlayAcPowerScheme = "00000000-0000-0000-0000-000000000000"
        ActiveOverlayDcPowerScheme = "961cc777-2547-4f9d-8174-7d86181b8a7a" }
}
'''


class CompareTest(Temporary):
    """compare on a Windows PC, end to end over the stand-ins: the plan, the runs, the records and the report."""

    LOOP = "The phone answers without a network. " * 40
    ONE_WORD = "the the the the " * 60
    WORD_FAILURE = "the reply was the same word over and over, so the model did not run correctly here"
    FEW = "On the CPU, no order between LiteRT-LM and llama.cpp: too few starts. An order needs 3 of each engine that count: "
    BROKEN = "On the CPU, no order between LiteRT-LM and llama.cpp: a reply failed the text check."

    def setUp(self):
        super().setUp()
        self.home = self.temp / "\u5c71\u7530 \u592a\u90ce"
        self.home.mkdir()
        self.environment(HOME=str(self.home), USERPROFILE=str(self.home), STAND_IN_ANSWER=ANSWER,
                         STAND_IN_ADAPTER=f"{NVIDIA}, arch=blackwell, vendor=nvidia, backend=Direct3D 12, "
                                          "adapterType=Discrete GPU")
        os.environ.pop("STAND_IN_CRASH", None)
        self.short("CPU")
        self.short("GPU")
        self.engines = stand_in_engines(self.temp / "engines")
        self.facts = dict(FACTS)
        self.use(compare_starts, "CLOCK_SPARE", 10)  # the stand-ins answer at once
        self.use(prompt_clock, "CLOCK_ROOM", 10)
        self.use(windows_pc, "here", return_value=True)
        self.use(windows_pc, "memory", return_value=(32 * 2**30, 20 * 2**30))
        self.use(os, "cpu_count", return_value=16)  # the PC of the stand-ins, however many this host has
        self.load, self.busy_starts, self.others = QUIET, {}, {"quiet": True, "othersCpuPercent": 2.0}
        self.busy_runs, self.wrong, self.reads = {}, {}, 0

        def read(what):
            """busy_starts: the load right before the third start is under 3, the one right after it under -3."""
            if what == "facts":
                return self.facts
            self.reads += 1
            place = (self.reads + 1) // 2
            return self.busy_starts.get(place if self.reads % 2 else -place, self.load)

        def others(*_):
            """busy_runs: the third run of the fourth start is under (4, 3)."""
            place = (self.reads + 1) // 2
            self.runs_seen[place] += 1
            return self.busy_runs.get((place, self.runs_seen[place]), self.others)
        self.runs_seen = collections.Counter()
        self.use(windows_pc, "others", side_effect=others)
        self.use(windows_pc, "powershell", side_effect=read)
        start = pc.start_engine

        def start_engine(command, engine, model, log, gate):
            number = int(re.search(r"-(\d)(-again)?\.log$", log.name)[1])
            answer = self.wrong.get(self.reads // 2 + 1, os.environ["STAND_IN_ANSWER"])
            with patch.dict(os.environ, STAND_IN_SPEED=str([0.99, 1.0, 1.01][number - 1]), STAND_IN_ANSWER=answer):
                return start(command, engine, model, log, gate)
        self.use(pc, "start_engine", side_effect=start_engine)
        self.use(windows_pc.QuietGate.__init__, "__defaults__", (read, 0, lambda s: None, lambda: 0.0))
        self.use(engines, "present", side_effect=lambda *_: self.engines)
        self.use(engines, "llama_server", side_effect=python_server)
        self.sleeps = []
        self.use(pc.time, "sleep", side_effect=lambda s, pause=pc.time.sleep: self.sleeps.append(s) or pause(min(s, 0.05)))
        _, model, known = compare.resolve_model("Qwen/Qwen3-0.6B")
        self.files = [dict(file, bytes=1000) for file in quiet(compare.select_files, model, known, "w4", {}, "windows")[0]
                      if file["runtime"] in pc.RUNTIMES]
        sources = self.temp / "models \u30e2\u30c7\u30eb"
        for file in self.files:
            source = sources / file["runtime"]
            source.mkdir(parents=True)
            (source / file["file"]).write_bytes(file["runtime"].encode())
        self.use(compare, "published_source", side_effect=lambda file: sources / file["runtime"])
        chosen = [dict(file, model_id=f"org/{file['runtime']}") for file in self.files]
        self.choose = self.use(pc, "choose_files", side_effect=lambda args: (model, chosen))

    def short(self, on, **wrong):
        """What the engines answer to the short questions there: all four rightly, but for the ones given by their place."""
        answers = ["The capital of France is Paris.", "42", "Tuesday", "H2O"]
        for place, answer in wrong.items():
            answers[int(place[1:])] = answer
        self.environment(**{f"STAND_IN_SHORT_{on}": json.dumps(dict(zip([q for q, _ in answer_check.QUESTIONS], answers)))})

    def compare(self, *extra, threads=4, cached=True):
        """threads: --threads, without which the CPU has no order; None leaves each engine its default."""
        if cached and "--dry-run" not in extra and engines.LITERT in self.engines:
            file = next(f for f in self.files if f["runtime"] == engines.LITERT)
            model = self.temp / "models モデル" / engines.LITERT / file["file"]
            directory = pc.cache_for(file, self.engines[engines.LITERT])
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"{model.name}_{int(model.stat().st_mtime)}_{model.stat().st_size}.xnnpack_cache").write_bytes(b"weights")
        extra += () if threads is None else ("--threads", str(threads))
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, STAND_IN_THREADS=str(threads or 4)), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = compare.main(["Qwen/Qwen3-0.6B", "--set", "w4", "--device", "windows", *extra])
        return code, out.getvalue(), err.getvalue()

    @staticmethod
    def last(out):
        """The last line of the report itself: the ones that name the folder come behind it."""
        return next((line for line in reversed(out.splitlines()) if line.startswith(("Not all checks", "Everything was", "All checks"))), "")

    def campaign(self):
        folder, = (self.home / ".cache/edge-llm-bench/compare").glob("*/raw/*")
        return folder

    def test_a_comparison(self):
        code, out, err = self.compare()
        self.assertEqual((code, err), (0, ""), out)
        folder = self.campaign()
        table = [line for line in out.splitlines() if line.startswith("| l")]
        self.assertEqual([line.split(" | ")[0][2:] for line in table],
                         ["litert-lm-gpu", "llama.cpp-cuda", "litert-lm-cpu", "llama.cpp"] * 2)
        self.assertIn(f"| litert-lm-gpu | {NVIDIA} | 5000.00 | 2.00 | 500.00 | 2.00 | 3 | no text |", out)
        self.assertIn(f"| litert-lm-gpu | {NVIDIA} | 4000.00 | 2.00 | 500.00 | 2.00 | 3 | 0 fail / 12 checked |", out)
        self.assertIn(f"| llama.cpp-cuda | {NVIDIA} | 4000.00 | 2.00 | 400.00 | 2.00 | 3 | 0 fail / 12 checked |", out)
        self.assertIn("| litert-lm-cpu | CPU, 4 threads | 500.00 | 2.00 | 50.00 | 2.00 | 3 |", out)
        self.assertIn("| llama.cpp | CPU, 4 threads | 1000.00 | 2.00 | 100.00 | 2.00 | 3 |", out)
        # the engine that goes first changes with every round
        turns = [line.split()[1] for line in out.splitlines() if re.match(r"\[\d+/24\] ", line)]
        self.assertEqual([line.split(": ")[1] for line in out.splitlines() if re.match(r"\[\d+/24\] ", line)],
                         [pc.TEXT] * 12 + [pc.NATIVE] * 12)  # one task to its end before the next one
        gpu, cpu = ["litert-lm-gpu", "llama.cpp-cuda"], ["litert-lm-cpu", "llama.cpp"]
        self.assertEqual(turns, (gpu + cpu + gpu[::-1] + cpu[::-1] + gpu + cpu) * 2)
        self.assertRegex(out, r"\nAbout \d+ minutes to go\.\n\[5/24\] ")
        self.assertEqual(sum(5 < seconds <= pc.PAUSE_SECONDS for seconds in self.sleeps), 23)  # between any two starts
        # 5000 tok/s to the end of the prompt are 4952 to the first token of the answer
        self.assertEqual([line for line in out.splitlines() if line.startswith("On the ")], [
            "On the GPU (LiteRT-LM through WebGPU on Direct3D 12, llama.cpp through CUDA), the two are about the same at reading the prompt, within 5 %: LiteRT-LM 3937 to 4016, llama.cpp 3960 to 4040 tok/s.",
            "On the GPU (LiteRT-LM through WebGPU on Direct3D 12, llama.cpp through CUDA), LiteRT-LM is 1.25 times as fast as llama.cpp at writing the answer.",
            # LiteRT-LM runs from its package here, the fastest form that the table knows for it
            "On the CPU, with 4 threads each, llama.cpp is 2.51 times as fast as LiteRT-LM at reading the prompt.",
            "On the CPU, with 4 threads each, llama.cpp is 2.00 times as fast as LiteRT-LM at writing the answer.",
            "On the GPU (LiteRT-LM through WebGPU on Direct3D 12, llama.cpp through CUDA), LiteRT-LM is 1.24 times as fast as llama.cpp at reading the prompt.",
            "On the GPU (LiteRT-LM through WebGPU on Direct3D 12, llama.cpp through CUDA), LiteRT-LM is 1.25 times as fast as llama.cpp at writing the answer.",
            "On the CPU, with 4 threads each, llama.cpp is 2.02 times as fast as LiteRT-LM at reading the prompt.",
            "On the CPU, with 4 threads each, llama.cpp is 2.00 times as fast as LiteRT-LM at writing the answer."])
        self.assertEqual(out.count(f"\n{compare_starts.TO_THE_FIRST_TOKEN}\n"), 2)
        self.assertEqual(self.last(out), "All checks passed. Under each table stands which engine is faster, or why neither is called so.")
        self.assertIn("\nWarm: each engine started 3 times for a task, the engines in turns. The number of a start is the median of "
                      "its runs 2 to 4; the first run never counts. The speeds are the medians of the starts.\n", out)
        self.assertIn("How the next token is picked: LiteRT-LM by its own default, which the model file can set, llama.cpp "
                      "always the likeliest one.", out)
        self.assertIn("Do not compare these numbers with the Windows records of this repository.", out)
        self.assertNotIn("busy", out)
        self.assertIn("Power: plugged in, battery 94 %; plan: Balanced; mode: Best performance", out)
        self.assertEqual(out.count("LiteRT-LM on the CPU ran YNNPACK and XNNPACK. In the log's count for writing the answer, "
                                   "YNNPACK took 1921 of the 2091 operations, XNNPACK 113 of the rest.\n"), 1)
        self.assertNotIn(self.home.name, out)  # a person's name, and the report is pasted into issues
        self.assertNotIn("Warning", out)
        self.assertNotIn("Failed", out)
        self.assertIn('How the answers to the text prompt start:\n  litert-lm-cpu: "1. On-device AI answers without the cloud or a '
                      'network. A traveller can ask for a word in a tunnel o..."\n', out)
        self.assertEqual(out.count(': "1. On-device AI answers'), 4)
        self.assertIn("\nRight answers to four short questions: litert-lm-cpu 4, litert-lm-gpu 4, llama.cpp-cuda 4, llama.cpp 4.\n",
                      out)
        self.assertEqual(sum("LITERTLM_ANSWERS" in log.read_text("utf-8") for log in folder.glob("*.log")), 2)  # once a processor
        out.encode("cp932")  # every line can be written in a Japanese console's code page
        records = [json.loads(line) for path in folder.glob("*.jsonl") for line in path.read_text("utf-8").splitlines()]
        self.assertEqual(len(records), 24 * 4)
        self.assertEqual({(r["conditions"]["start"], r["conditions"]["run"], r["metrics"]["coldRun"]) for r in records},
                         {(start, run, run == 1) for start in (1, 2, 3) for run in (1, 2, 3, 4)})
        replies = [r for r in records if r["runtime"] == "litert-lm-gpu" and "outputSample" in r]
        self.assertEqual([(r["outputSample"], r["metrics"]["promptTokenCount"], r["conditions"]["sampler"]) for r in replies],
                         [(ANSWER, 1355, "engine-default")] * 12)
        self.assertEqual({r["conditions"]["hostDuring"]["othersCpuPercent"] for r in records}, {2.0})
        self.assertEqual({r["platform"] for r in records}, {"windows"})
        self.assertEqual({(r["conditions"]["hostBefore"]["quiet"], r["conditions"]["hostAfter"]["quiet"]) for r in records},
                         {(True, True)})
        self.assertEqual(set(json.loads((folder / "artifact_hashes.json").read_text())), {r["id"] for r in records})
        self.assertIn(f"This report again: .\\bench.cmd compare --report {folder.name}\n", out)
        for name in (folder, folder.name):
            code, again, err = self.report(name)
            self.assertEqual((code, err), (0, ""))
            self.assertIn(again.strip(), out)

    def test_the_report_names_the_text_that_litert_read(self):
        code, out, err = self.compare("--native-prompt", "text")
        self.assertEqual((code, err), (0, ""), out)
        names = [line.split(" | ")[0][2:] for line in out.splitlines() if line.startswith("| l")]
        self.assertEqual(names, ["litert-lm-gpu", "llama.cpp-cuda", "litert-lm-cpu", "llama.cpp",
                                 "litert-lm-gpu native-prompt=text", "llama.cpp-cuda", "litert-lm-cpu native-prompt=text", "llama.cpp"])
        self.assertIn(f"\nIn {pc.NATIVE}, LiteRT-LM read a text (native-prompt=text) and llama.cpp synthetic tokens. ", out)
        self.assertNotIn("has a prompt of synthetic tokens", out)

    def test_what_the_page_reads_of_a_start(self):
        """Passes 2 to 4 of each start, and when LiteRT-LM's first token was there at the latest: its engine counts from the moment it
        opened, and the runner knows how long that run waited for its turn."""
        self.assertEqual(self.compare()[0], 0)
        records = [json.loads(line) for path in self.campaign().glob("*.jsonl") for line in path.read_text("utf-8").splitlines()]
        starts = collections.defaultdict(list)
        for record in records:
            starts[record["provenance"]["rawLog"]].append(record)
        self.assertEqual({len({record["timestamp"] for record in start}) for start in starts.values()}, {1})
        self.assertEqual({(r["task"] == pc.TEXT, r["conditions"].get("countedPass"), r["conditions"].get("iterationIndex")) for r in records},
                         {(True, 4, number) for number in (1, 2, 3, 4)} | {(False, None, None)})
        for record in records:
            if record["conditions"]["run"] == 1 or not record["runtime"].startswith("litert"):
                continue
            metrics = record["metrics"]
            prompt = 1000 * metrics["promptTokenCount"] / metrics["promptTokensPerSecond"]
            step = 1000 / metrics["decodeTokensPerSecond"]
            self.assertGreaterEqual(metrics["firstStepAtMostMS"], 0.99 * step, record["runtime"])
            self.assertLess(metrics["firstStepAtMostMS"], step + 50, (record["runtime"], prompt))

    def report(self, folder):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = compare.main(["--report", str(folder)])
        return code, out.getvalue(), err.getvalue()

    def test_a_gpu_without_cuda_takes_vulkan_on_the_same_gpu(self):
        self.engines.pop(engines.LLAMA_CUDA)
        os.environ["STAND_IN_ADAPTER"] = f"{INTEL}, vendor=intel, adapterType=Integrated GPU"
        code, out, _ = self.compare("--quick")
        self.assertEqual(code, 0, out)
        self.assertIn(f"| llama.cpp-gpu | {INTEL} | 3960.00 |", out)

    def test_two_different_gpus_get_no_ratio(self):
        os.environ["STAND_IN_ADAPTER"] = f"{INTEL}, vendor=intel, adapterType=Integrated GPU"
        code, out, _ = self.compare()
        self.assertEqual(code, 0, out)
        self.assertIn(f"On the GPU, no order: litert-lm-gpu ran on {INTEL}, llama.cpp-cuda on {NVIDIA}.", out)
        self.assertNotRegex(out, "On the GPU.* times as fast")

    def test_two_routes_to_the_gpu_have_no_order(self):
        """LiteRT-LM's second start of each task goes through Vulkan, the others through Direct3D 12."""
        real, usual = pc.litert_runs, os.environ["STAND_IN_ADAPTER"]

        def runs(engine, model, start, *rest):
            route = usual.replace("Direct3D 12", "Vulkan") if start["number"] == 2 else usual
            with patch.dict(os.environ, STAND_IN_ADAPTER=route):
                return real(engine, model, start, *rest)
        with patch.object(pc, "litert_runs", side_effect=runs):
            code, out, err = self.compare()
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(out.count("On the GPU, no order between LiteRT-LM and llama.cpp: the starts of one engine did not all "
                                   "take the same way to the GPU."), 2)
        self.assertNotRegex(out, "On the GPU.* times as fast|through None")
        self.assertEqual(out.count("On the CPU, with 4 threads each, llama.cpp is "), 4)

    def test_a_software_adapter_is_no_gpu_number(self):
        os.environ["STAND_IN_ADAPTER"] = "Microsoft Basic Render Driver, vendor=microsoft, adapterType=CPU"
        code, out, err = self.compare("--quick")
        self.assertEqual(code, 2)
        self.assertIn("Failed: litert-lm-gpu native-benchmark-1024x256, start 1: LiteRT-LM found no real GPU", out)
        self.assertRegex(out, r"\| litert-lm-gpu \| GPU \| - \| - \| - \| - \| 0 \| no number: long-context-1024-gen256 has no run that counts \|")
        self.assertIn("| litert-lm-cpu | CPU, 4 threads | 495.00 |", out)  # the rest is measured all the same
        self.assertEqual((err, self.last(out)), ("", "Not all checks passed. LiteRT-LM (GPU) has no speed: the measurement did not finish."))

    def test_an_engine_that_crashes_leaves_its_last_line(self):
        os.environ["STAND_IN_CRASH"] = "CUDA0"
        code, out, _ = self.compare("--quick")
        self.assertEqual(code, 2)
        self.assertIn("Failed: llama.cpp-cuda native-benchmark-1024x256, start 1: it ended with code 1: error: failed to "
                      "allocate buffer", out)

    def test_one_failed_start_leaves_two(self):
        real, asked = pc.llama_runs, []

        def runs(*args):
            asked.append(1)
            if len(asked) == 4:  # the CPU's text task in the second round
                raise ValueError("it did not load the model")
            return real(*args)
        with patch.object(pc, "llama_runs", side_effect=runs):
            code, out, err = self.compare()
        self.assertEqual(code, 2)
        self.assertIn("Failed: llama.cpp long-context-1024-gen256, start 2: it did not load the model", out)
        self.assertIn("| llama.cpp | CPU, 4 threads | 1000.00 | 2.00 | 100.00 | 2.00 | 2 | 0 fail / 8 checked |", out)
        self.assertIn(self.FEW + "1 more of llama.cpp.", out)
        self.assertEqual(out.count("times as fast as "), 5)
        self.assertEqual(self.last(out), "Not all checks passed. For llama.cpp on the long text, 2 of the 3 starts count. The lines under the "
                                         "tables say why.")
        self.assertEqual(err, "")

    def test_the_gpu_of_llama_cpp_stays_the_same(self):
        """LiteRT-LM's first GPU start fails, so llama.cpp takes its own first GPU. LiteRT-LM then names another one."""
        self.engines.pop(engines.LLAMA_CUDA)
        os.environ["STAND_IN_ADAPTER"] = f"{INTEL}, vendor=intel, adapterType=Integrated GPU"
        real, asked = pc.litert_runs, []

        def runs(*args):
            asked.append(1)
            if len(asked) == 1:
                raise ValueError("no luck")
            return real(*args)
        with patch.object(pc, "litert_runs", side_effect=runs):
            code, out, _ = self.compare()
        self.assertEqual(code, 2)
        self.assertEqual(out.count(f"| llama.cpp-gpu | {NVIDIA} |"), 2)
        self.assertEqual(out.count(f"On the GPU, no order: litert-lm-gpu ran on {INTEL}, llama.cpp-gpu on {NVIDIA}."), 2)

    def test_a_failure_names_no_folder_of_the_user(self):
        missing = self.home / "models" / "m.gguf"
        with patch.object(pc, "llama_runs", side_effect=OSError(2, "No such file or directory", str(missing))):
            code, out, err = self.compare("--quick")
        self.assertEqual(code, 2)
        self.assertRegex(out, r"Failed: llama.cpp native-benchmark-1024x256, start 1: .*'~.*m\.gguf'")
        self.assertNotIn(self.home.name, out + err)
        self.assertEqual(pc.without_folders(f"{self.home}: {pc.matrix.REPO}"), "~: <checkout>")

    def test_a_broken_reply_has_no_speed(self):
        os.environ["STAND_IN_ANSWER"] = "!" * 240
        code, out, _ = self.compare("--quick")
        self.assertEqual(code, 2)
        text, native = out.split(f" | {pc.NATIVE} |", 1)
        self.assertRegex(text, r"\| - \| - \| - \| - \| 0 \| 4 fail / 4 checked")
        self.assertIn("| no text |", native)
        self.assertIn("gave a broken reply on the long text", self.last(out))
        self.assertNotIn("times as fast", out)

    def test_one_word_from_each_of_two_different_models(self):
        os.environ["STAND_IN_ANSWER"] = self.ONE_WORD
        code, out, err = self.compare("--quick")
        self.assertEqual((code, err), (2, ""), out)
        empty = "| - | - | - | - | 0 | "
        self.assertEqual(out.count(f"{empty}4 fail / 4 checked ({self.WORD_FAILURE}) |"), 4, out)
        self.assertEqual(out.count("| no text |"), 4)
        self.assertIn("gave a broken reply on the long text", self.last(out))
        self.assertNotIn("times as fast", out)

    def test_every_engine_repeats_one_word_on_the_same_model(self):
        for file in pc.choose_files(None)[1]:
            file["model_id"] = file["repo"]
        os.environ["STAND_IN_ANSWER"] = self.ONE_WORD
        code, out, err = self.compare()
        self.assertEqual((code, err), (0, ""), out)
        rows = [line for line in out.splitlines() if line.startswith("| l")]
        self.assertEqual([len(rows), sum(" (the model itself repeats this word) |" in row for row in rows)], [8, 8], out)
        self.assertRegex(out, r"On the CPU.* times as fast")
        self.assertRegex(out, r"On the GPU.* times as fast")

    def test_every_reply_repeats_itself(self):
        """The speeds stand with the words beside them, and nobody may use them as a result."""
        os.environ["STAND_IN_ANSWER"] = self.LOOP
        code, out, _ = self.compare("--quick")
        self.assertEqual(code, 2)
        rows = [line for line in out.splitlines() if line.startswith("| l")]
        self.assertEqual([len(rows), sum(" (the reply repeats itself) |" in row for row in rows)], [8, 8], out)
        self.assertEqual(self.last(out), "Not all checks passed. " + " ".join(
            f"{name}: the reply repeats itself. Its speeds are as measured but are not ranked."
            for name in ("LiteRT-LM (GPU)", "llama.cpp (CUDA)", "LiteRT-LM (CPU)", "llama.cpp")))
        self.assertNotIn("times as fast", out)

    def test_a_wrong_answer_that_only_the_gpu_gives(self):
        self.short("GPU", _0="The capital of France is Lille.")
        code, out, err = self.compare("--quick")
        self.assertEqual(code, 2)
        for runtime in ("litert-lm-gpu", "llama.cpp-cuda"):
            self.assertEqual(out.count(f'| {runtime} | {NVIDIA} | - | - | - | - | 0 | the answer was wrong: "The capital of France is '
                                       'Lille." to "What is the capital of France? Answer in one short sentence." On the CPU this '
                                       'file says "The capital of France is Paris." |'), 2)
        self.assertIn("| litert-lm-cpu | CPU, 4 threads | 495.00 |", out)
        self.assertIn("four short questions: litert-lm-cpu 4, litert-lm-gpu 3, llama.cpp-cuda 3, llama.cpp 4.", out)
        self.assertEqual(err, "")
        self.assertRegex(self.last(out), r"^Not all checks passed\. LiteRT-LM \(GPU\) has no speed: the answer was wrong: .The capital of France is Lille.*\. "
                                         r"llama\.cpp \(CUDA\) has no speed: the answer was wrong: ")
        kept = json.loads((self.campaign() / "litert-lm-gpu.answers.json").read_text("utf-8"))
        self.assertEqual((kept["runtime"], kept["backend"], kept["answers"][0]["text"], kept["answers"][0]["right"]),
                         ("litert-lm", "gpu", "The capital of France is Lille.", False))

    def test_an_answer_that_the_limit_cut(self):
        """Its length in tokens says so: a right answer of many letters stays."""
        self.short("CPU", _0="Paris. " + ANSWER.replace("\n", " ") + " " + ANSWER[::-1].replace("\n", " "))
        self.assertEqual(self.compare("--quick")[0], 0)
        self.environment(STAND_IN_SHORT_TOKENS="1024")
        code, out, _ = self.compare("--quick")
        self.assertEqual(code, 2)
        self.assertEqual(out.count("| 0 | the answer was cut: it had not ended after 1,024 tokens, to "), 4)

    def test_a_question_the_file_gets_wrong_everywhere(self):
        self.short("CPU", _2="Monday.")
        self.short("GPU", _2="Monday.")
        code, out, err = self.compare("--quick")
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(out.count('said "Monday." to "What day comes after Monday? Answer with one word." A small model can miss '
                                   "one, so the row keeps its speed."), 4)
        self.assertEqual(out.count("; 4-bit file, wrong answer to 1 of 4 short questions | "), 8)  # beside every speed
        self.assertRegex(out, r'Wrong answer: litert-lm-gpu .* its speed\. The 8-bit file litert-community/Qwen3-0\.6B/Qwen3-0\.6B\.litertlm '
                              r'said ".+", which is (right|wrong too) \(this repository.s check on a CPU, Linux .*, 20\d\d-\d\d-\d\d\)\.\n')

    def test_what_the_8_bit_file_said_on_this_pc(self):
        (model, four), (_, _, known) = pc.choose_files(None), compare.resolve_model("Qwen/Qwen3-0.6B")
        eight = [dict(file, bytes=1000, model_id=f"org8/{file['runtime']}")
                 for file in quiet(compare.select_files, model, known, "w8", {}, "windows")[0] if file["runtime"] in pc.RUNTIMES]
        for file in eight:
            (compare.published_source(file) / file["file"]).write_bytes(b"x")
        self.choose.side_effect = lambda args: (model, eight if args.set == "w8" else four)
        self.short("GPU", _1="41")
        self.short("CPU", _1="41")
        code, out, _ = self.compare("--quick", "--set", "w8")
        self.assertEqual((code, out.count("; 8-bit file, wrong answer to 1 of 4 short questions | ")), (0, 8), out)
        self.assertEqual(out.count("so the row keeps its speed.\n"), 4)  # nothing beside it
        self.short("CPU", _2="Monday.")
        self.short("GPU", _1="40", _2="Monday.")
        self.short("CPU", _1="40", _2="Monday.")
        code, out, _ = self.compare("--quick")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("; 4-bit file, wrong answer to 2 of 4 short questions | "), 8)
        self.assertEqual(out.count('its speed. On this PC the 8-bit file said "Tuesday", which is right.\n'), 4)
        self.assertEqual(out.count('its speed. On this PC the 8-bit file said "41", which is wrong too.\n'), 4)

    def test_which_answers_leave_no_speed(self):
        def answers(*texts, cut=False):
            return {question: {"question": question, "expects": want, "text": text, "hit_the_limit": cut, "right": answer_check.judge(text, want)}
                    for (question, want), text in zip(answer_check.QUESTIONS, texts)}
        good = answers("Paris", "42", "Tuesday", "H2O")
        for mine, cpu, why in (
                (good, good, None), (answers("Lyon", "42", "Tuesday", "H2O"), {}, None),
                (answers("Lyon", "42", "Tuesday", "H2O"), good, '"Lyon" to "What is the capital of France?'),
                (answers("Lyon", "41", "Friday", "H2O"), {}, '"Lyon" to '),
                (answers("Paris", "42", "", "H2O"), {}, '"" to "What day comes after Monday?'),
                (answers("Paris " * 60, "42", "Tuesday", "H2O"), {}, '"Paris Paris '),
                (answers("Paris", "42", "Tuesday", "H2O", cut=True), good, 'the answer was cut: it had not ended after 1,024 tokens, to ')):
            found = compare_starts.wrong_answer(mine, cpu)
            self.assertEqual(found is None, why is None, found)
            self.assertIn(why or "", found or "")
        self.assertEqual(compare_starts.said({"text": "<think>a|b</think>\nc|d\n" + "e" * 80}), f'"c/d {"e" * 56}..."')

    def test_an_engine_that_does_not_answer_the_short_questions(self):
        """The timed runs stay in the records, and the next start asks again. Here there is none."""
        self.environment(STAND_IN_SHORT_GPU="{}")
        code, out, err = self.compare("--quick")
        self.assertEqual(code, 2)
        self.assertIn("failed: no answers to the short questions: KeyError: 'What is the capital of France?", out)
        self.assertEqual(out.count(f"| {NVIDIA} | - | - | - | - | 0 | no number: it did not answer the short questions |"), 4)
        self.assertIn("| litert-lm-cpu | CPU, 4 threads | 495.00 |", out)
        self.assertIn("four short questions: litert-lm-cpu 4, llama.cpp 4.", out)
        self.assertTrue((self.campaign() / "litert-lm-gpu-text-1.jsonl").is_file())

    def test_another_context_than_asked(self):
        self.environment(STAND_IN_CONTEXT="4096")
        code, out, _ = self.compare("--quick")
        self.assertEqual(code, 2)
        self.assertEqual(out.count("  failed: LiteRT-LM made a context of 4096 tokens, not 2048"), 4)
        self.assertEqual(out.count("  failed: llama.cpp made a context of 4096 tokens, not 2048"), 4)
        self.assertEqual(out.count(" | - | - | - | - | 0 | "), 8)

    def test_a_file_made_for_another_context(self):
        """LiteRT-LM's file keeps the length it was made for, so llama.cpp gets the same. The log does not name it. A longer text fits."""
        self.environment(STAND_IN_NAMES_NO_CONTEXT="1", STAND_IN_ASKED="4096", STAND_IN_PROMPT_TOKENS="1883")
        file, = (file for file in pc.choose_files(None)[1] if file["runtime"] == "litert-lm")
        file["fixed_context"] = 4096
        code, out, err = self.compare()
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual((out.count("| ctx=4096 |"), out.count("ctx=2048"), compare_starts.NO_CONTEXT in out), (2, 0, False))
        self.assertIn("times as fast", out)
        records = [json.loads(line) for path in self.campaign().glob("*.jsonl") for line in path.read_text("utf-8").splitlines()]
        self.assertEqual({(record["conditions"]["contextTokens"], record["metrics"]["contextTokensConfigured"]) for record in records}, {(4096, 4096)})
        self.assertEqual({record["conditions"].get("contextReadFrom") for record in records}, {"model file", None})
        self.assertEqual(self.report(self.campaign().name)[0], 0)

    def test_a_text_that_does_not_fit(self):
        """No later start changes that: the text costs its own rows only. The four questions are asked behind the benchmark."""
        self.environment(STAND_IN_PROMPT_TOKENS="1883")
        code, out, err = self.compare(threads=8)
        why = "his model's tokenizer makes 1,883 tokens of it, and only 1,792 leave room for the reply."
        self.assertEqual((code, err), (2, ""))
        self.assertEqual([out.count(f"[{n}/24]") for n in (1, 2, 12, 13, 24)], [1, 0, 0, 1, 1])
        self.assertIn(f"\n  Left out: the long text. T{why} The 12 starts of the benchmark run.\n", out)
        self.assertEqual(self.last(out), f"Not all checks passed. No engine has a speed on the long text: t{why}")
        self.assertRegex(out, r"\nOn the CPU, with 8 threads each, \S+ is [\d.]+ times as fast as")
        self.assertIn("Right answers to four short questions: ", out)
        self.assertNotRegex(out, r"failed|\| long-context|did not answer the short questions|did not run|asks a question")
        self.assertEqual(len(list(self.campaign().glob("*.answers.json"))), 4)
        again, later, _ = self.report(self.campaign())
        self.assertEqual((again, self.last(later)), (2, self.last(out)))
        with patch.object(pc.http.client, "HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 400
            response.read.return_value = json.dumps({"error": {"code": 400, "message": "the request exceeds the available context size",
                                                               "type": "exceed_context_size_error", "n_prompt_tokens": 2100, "n_ctx": 2048}}).encode()
            with self.assertRaisesRegex(pc.TextTooLong, "makes 2,100 tokens of it, and only 1,792 leave room"):
                pc.request(1, "/completion", {})

    def test_a_context_that_nobody_knows(self):
        self.environment(STAND_IN_NAMES_NO_CONTEXT="1")
        code, out, _ = self.compare()
        self.assertEqual(code, 0)
        self.assertEqual(out.count(f": {compare_starts.NO_CONTEXT}."), 4)
        self.assertNotIn("times as fast", out)

    def test_a_gpu_path_that_took_little(self):
        self.environment(STAND_IN_TAKEN_GPU="3 out of 312")
        code, out, _ = self.compare()
        self.assertEqual(code, 0)
        self.assertEqual(out.count("On the GPU, no order between LiteRT-LM and llama.cpp: LiteRT-LM's GPU path took 3 of the "
                                   "312 operations for writing the answer."), 2)
        self.assertIn("LiteRT-LM on the GPU: 3 of the 312 operations for writing the answer ran there.", out)
        self.assertEqual(out.count("times as fast as "), 4)

    def test_a_cpu_library_that_took_little(self):
        self.environment(STAND_IN_TAKEN="9 out of 400")
        self.no_gpu()
        code, out, err = self.compare()
        self.assertEqual(code, 2)
        self.assertEqual(out.count("  failed: LiteRT-LM's CPU library took 122 of the 400 operations of "), 6)
        self.assertEqual((err, self.last(out)), ("", "Not all checks passed. LiteRT-LM (CPU) has no speed: the measurement did not finish."))
        self.assertNotIn("times as fast", out)

    def test_each_engine_with_its_own_number_of_threads(self):
        """Both CPU speeds are there, and no word on which engine is faster: 4 threads against 16 are not the same settings."""
        code, out, err = self.compare(threads=None)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("| litert-lm-cpu | CPU, 4 threads | 500.00 | 2.00 | 50.00 | 2.00 | 3 |", out)
        self.assertIn("| llama.cpp | CPU, 16 threads | 1000.00 | 2.00 | 100.00 | 2.00 | 3 |", out)
        self.assertEqual([line for line in out.splitlines() if line.startswith("On the CPU, ")], 2 * [
            "On the CPU, no order between LiteRT-LM and llama.cpp: LiteRT-LM ran with 4 threads and llama.cpp with 16, each "
            "engine's own default. `--threads N` gives both the same number."])
        self.assertEqual(out.count("On the GPU (LiteRT-LM through WebGPU on Direct3D 12, llama.cpp through CUDA), LiteRT-LM is 1.25 times as fast as llama.cpp at writing the answer."), 2)
        self.assertIn("\nThreads on the CPU: each engine's own default.\n", out)
        self.assertLess(out.index("\nOn the CPU each engine takes its own number of threads. Unless the two are the same, "), out.index("[1/24]"))

    def test_the_same_number_of_threads(self):
        code, out, err = self.compare(threads=7)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(out.count("| CPU, 7 threads |"), 4)
        self.assertEqual(out.count("On the CPU, with 7 threads each, llama.cpp is 2.00 times as fast as LiteRT-LM at writing"), 2)
        self.assertIn("\nThreads on the CPU: 7 for each engine, as asked.\n", out)
        self.assertNotIn("its own number of threads", out)
        self.assertIn("Do not compare", out)
        records = [json.loads(line) for log in self.campaign().glob("*.jsonl") for line in log.read_text("utf-8").splitlines()]
        self.assertEqual({(r["conditions"]["backend"], r["conditions"].get("threads")) for r in records}, {("cpu", 7), ("gpu", None)})

    def test_an_engine_that_takes_another_number_of_threads(self):
        """What llama.cpp's own log says counts, not what it was asked for."""
        self.environment(STAND_IN_LLAMA_THREADS="3")
        code, out, err = self.compare("--quick")
        self.assertEqual(code, 2)
        self.assertEqual(out.count("  failed: llama.cpp ran with 3 threads, not 4"), 2)
        self.assertEqual((err, self.last(out)), ("", "Not all checks passed. llama.cpp has no speed: the measurement did not finish."))

    def test_a_number_of_threads_this_pc_does_not_have(self):
        for count in (0, -1, os.cpu_count() + 1):
            code, _, err = self.compare("--dry-run", threads=count)
            self.assertEqual(code, 2)
            self.assertIn(f"--threads: this PC runs 1 to {os.cpu_count()} threads at a time, not {count}", err)

    def test_words_in_random_order_on_the_long_text(self):
        """LiteRT-LM's GPU starts 1, 6 and 9 answer the four short questions rightly, and the long text with a word salad."""
        salad = ("The phone of of cloud the was battery seven green to into local an ran quickly beside memory chair about offline zebra "
                 "when stone under it privacy makes river nine tall.")
        self.wrong = dict.fromkeys((1, 6, 9), salad)
        code, out, err = self.compare()
        self.assertEqual(code, 2)
        text, native = out.split(f" | {pc.NATIVE} |", 1)
        self.assertEqual(out.count(f"| litert-lm-gpu | {NVIDIA} | - | - | - | - | 0 | "), 1)
        self.assertIn(f"| litert-lm-gpu | {NVIDIA} | - | - | - | - | 0 | 12 fail / 12 checked", text)
        self.assertNotRegex(text, "On the GPU.* times as fast")
        self.assertRegex(native, "On the GPU.* times as fast")
        self.assertEqual(out.count("On the CPU, with 4 threads each, llama.cpp is "), 4)  # the CPU keeps its order
        self.assertRegex(self.last(out), r"^Not all checks passed\. .* gave a broken reply on the long text\. Its speed there is not a result\.")
        self.assertEqual(err, "")

    def test_a_start_off_the_clock_twice(self):
        """The repeat fails like the first try: the report tells the two apart."""
        real, calls = pc.check_clock, []

        def stands_still(metrics, seconds):
            calls.append(1)
            return real(metrics, seconds + (60 if len(calls) in (2, 36) else 0))
        with patch.object(pc, "check_clock", side_effect=stands_still):
            code, out, err = self.compare()
        self.assertEqual(code, 2, out)
        self.assertEqual(len(re.findall(r"\nFailed: litert-lm-gpu long-context-1024-gen256, start 1: .*\n", out)), 1)
        self.assertEqual(len(re.findall(r"\nFailed: litert-lm-gpu long-context-1024-gen256, start 1 \(repeat\): .*\n", out)), 1)
        self.assertEqual((err, self.last(out)), ("", "Not all checks passed. For LiteRT-LM (GPU) on the long text, 2 of the 3 starts count. "
                                                     "The lines under the tables say why."))

    def test_a_failed_reply_does_not_count(self):
        """Start 4 is llama.cpp's first one on the CPU."""
        self.wrong = {4: "!" * 240}
        code, out, err = self.compare()
        self.assertEqual((code, err), (2, ""), out)
        self.assertIn("| llama.cpp | CPU, 4 threads | 1005.00 | 1.00 | 100.50 | 1.00 | 2 | 4 fail / 12 checked", out)
        self.assertEqual(out.count(self.BROKEN), 1)
        self.assertEqual(self.last(out), "Not all checks passed. For llama.cpp on the long text, 2 of the 3 starts count. The lines under the "
                                         "tables say why. Qwen3-0.6B-Q4_0.gguf gave a broken reply on the long text. Its speed there is not a result.")

    def test_one_word_over_and_over_leaves_two_starts(self):
        self.wrong = {4: self.ONE_WORD}
        code, out, err = self.compare()
        self.assertEqual((code, err), (2, ""), out)
        self.assertIn(f"| llama.cpp | CPU, 4 threads | 1005.00 | 1.00 | 100.50 | 1.00 | 2 | 4 fail / 12 checked ({self.WORD_FAILURE}) |", out)
        self.assertEqual(out.count(self.BROKEN), 1)
        self.assertIn("For llama.cpp on the long text, 2 of the 3 starts count.", self.last(out))

    def test_a_reply_that_repeats_itself(self):
        """Start 4 is llama.cpp's first one on the CPU. Its speeds stay in the table, and no number of that file is in an order."""
        self.wrong = {4: self.LOOP}
        code, out, err = self.compare()
        self.assertEqual((code, err), (2, ""), out)
        words = "the reply repeats itself (4 of 12 runs)"
        self.assertEqual(out.count(f"| llama.cpp | CPU, 4 threads | 1000.00 | 2.00 | 100.00 ({words}) | 2.00 | 3 | "), 2, out)
        self.assertEqual(out.count(f"On the CPU, no order between LiteRT-LM and llama.cpp: llama.cpp: {words}."), 2)
        self.assertRegex(out, r"On the GPU.* times as fast")
        self.assertEqual(self.last(out), f"Not all checks passed. llama.cpp: {words}. Its speeds are as measured but are not ranked.")

    def no_gpu(self):
        self.engines = stand_in_engines(self.temp / "none", cuda=False)
        (self.engines[engines.LLAMA_VULKAN].folder / "devices.json").write_text("{}")
        self.use(bench_setup, "damaged", return_value=None)
        self.facts["gpus"] = [{"name": "Microsoft Basic Display Adapter", "driver": "10.0"}]

    def test_a_pc_without_a_gpu(self):
        self.no_gpu()
        code, out, _ = self.compare("--quick")
        self.assertEqual(code, 0, out)
        self.assertIn("No GPU was found: the CPU only.", out)
        self.assertNotIn("| litert-lm-gpu |", out)

    def test_a_pc_on_battery_is_warned_about(self):
        self.facts["power"] = dict(FACTS["power"], source="battery")
        code, out, _ = self.compare("--quick")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("Warning: This PC runs on its battery"), 2)  # before the runs and under the tables
        self.assertRegex(self.last(out), r"^Everything was measured\. This PC runs on its battery, .* Plug it in and measure again\.$")

    def test_a_gpu_that_llama_cpp_does_not_find(self):
        """On the GPU only LiteRT-LM has a number in the tables, and the report says why."""
        with patch.object(pc, "llama_gpu", return_value=(engines.LLAMA_VULKAN, [])):
            code, out, err = self.compare("--quick")
        self.assertEqual((code, err), (0, ""), out)
        why = "llama.cpp finds no GPU: its Vulkan build needs the driver of the GPU's maker."
        self.assertEqual((out.count("| litert-lm-gpu |"), out.count(why)), (2, 2))  # before the runs, and in the report
        self.assertEqual(self.report(self.campaign())[1].count(why), 1)

    def test_a_busy_pc_has_no_result(self):
        self.load = BUSY
        code, out, err = self.compare()
        self.assertEqual(code, 2)
        self.assertEqual((err, self.last(out)), ("", "Not all checks passed. For every row, 0 of the 3 starts count. The lines under the tables "
                                                     "say why. The PC was busy. Close other programs, then type the compare line again."))
        self.assertEqual(len(re.findall(r"^\| \S+ \| [^|]+ \| busy \| - \| busy \| - \| 0 \|", out, re.M)), 8)
        self.assertNotRegex(out, r"times as fast|\| \d+\.\d\d \|")
        self.assertIn(self.FEW + "3 more of LiteRT-LM and 3 more of llama.cpp.", out)
        self.assertEqual((out.count("Not counted: "), out.count("[again] ")), (32, 8))
        self.assertEqual(out.count("Rounds that do not count: 6. Run once more, with both engines: 2."), 2)
        self.assertIn("Not counted: litert-lm-gpu, native-benchmark-1024x256, start 3. The PC was busy before it started "
                      "(processor 61 %, GPU 4 %; most by another app).", out)
        self.assertNotIn("wsl", out)
        folder = self.campaign()
        code, again, err = self.report(folder.name)
        self.assertEqual(code, 2)
        self.assertIn(again.strip(), out)
        self.assertEqual((err, self.last(again)), ("", self.last(out)))
        # the records can be shared: a person's program has its name in one file that stays here
        named = {path.name for path in folder.iterdir() if "Teams" in path.read_text(encoding="utf-8", errors="replace")}
        self.assertEqual(named, {program_names.LOCAL_LOG})
        self.assertIn(f"The names of the other programs are in {program_names.LOCAL_LOG}, beside the records on this PC.\n", again)

    def test_a_start_that_does_not_fit_the_clock_runs_once_more(self):
        """The PC stands still for a moment in LiteRT-LM's first start on the GPU. An engine whose clock is always wrong has no
        number."""
        real, calls = pc.check_clock, []

        def stood_still(metrics, seconds):
            calls.append(1)
            return real(metrics, seconds + (60 if len(calls) == 2 else 0))
        with patch.object(pc, "check_clock", side_effect=stood_still):
            code, out, err = self.compare()
        self.assertEqual((code, err), (0, ""), out)
        self.assertRegex(out, r"Rounds that do not count: 1\. Run once more, with both engines: 1\.\n\[again\] litert-lm-gpu on the "
                              r"GPU: long-context.*\n\[again\] llama\.cpp-cuda on the GPU: long-context")
        self.assertRegex(out, r"\nFailed: litert-lm-gpu long-context-1024-gen256, start 1: by its own speeds the engine took .* s\. "
                              r"It ran once more\.\n")
        self.assertRegex(out, r"\| litert-lm-gpu \| .* \| 3 \| 0 fail / 12 checked \|")
        self.assertEqual(re.findall("about the same at (.*), within", out), ["reading the prompt"])     # the GPU's
        self.assertNotIn("no order at ", out)
        with patch.object(pc, "check_clock", side_effect=lambda metrics, seconds: real(metrics, seconds + 60)):
            code, out, err = self.compare()
        self.assertEqual(code, 2)
        self.assertNotIn("times as fast", out)
        self.assertEqual(out.count("[again] "), 8)
        self.assertNotIn("It ran once more", out)

    def check_cpu_lead(self, out, *, busy_slower, busy_faster=False):
        text, _ = out.split("| native-benchmark-1024x256 |", 1)
        lines = [line for line in text.splitlines() if line.startswith("On the CPU, with 4 threads each, ")]
        self.assertEqual(len(lines), 2, text)
        for line, ratio, task in zip(lines, ("2.51", "2.00"), ("reading the prompt", "writing the answer")):
            self.assertIn(f"llama.cpp is {ratio} times as fast as LiteRT-LM at {task}", line)
            self.assertEqual("other programs ran beside llama.cpp; it was faster all the same" in line, busy_faster, line)
            self.assertEqual("other programs ran beside 1 of the 3 launches of LiteRT-LM, and the order holds whatever "
                             "they would have shown alone" in line, busy_slower, line)

    def test_other_programs_on_half_a_core(self):
        """On the CPU a busy faster engine owes nothing. One busy launch of the slower engine leaves two quiet ones
        that still put it behind. Two busy launches can move its median beyond both quiet speeds."""
        waits = self.use(windows_pc.QuietGate, "for_an_order")
        self.use(pc, "REPEATS", 0)
        some = dict(QUIET, cpuPercent=5.0)     # 0.8 of a core
        # LiteRT-LM starts third and eighth on the CPU, llama.cpp fourth and seventh.
        for starts in ({3: some, 4: some}, {4: some}, {3: some}, {3: some, 8: some}):
            with self.subTest(starts=list(starts)):
                self.busy_starts, self.reads = starts, 0
                self.runs_seen.clear()
                waits.reset_mock()
                code, out, err = self.compare()
                self.assertEqual((code, err, self.last(out)), (0, "", "All checks passed. Under each table stands which engine is faster, or why neither is called so."), out)
                if 8 in starts:
                    text, _ = out.split("| native-benchmark-1024x256 |", 1)
                    self.assertEqual(text.count("On the CPU, with 4 threads each, no order at "), 2, text)
                    self.assertEqual(text.count("other programs ran beside a launch (0.8 cores, seen just before it)."), 2, text)
                else:
                    self.check_cpu_lead(out, busy_slower=3 in starts, busy_faster=4 in starts)
        self.assertEqual([call.args for call in waits.call_args_list], ([(6.25, 300)] + [(6.25, 30)] + [(3.125, 30)] * 2 + (
            [(6.25, 30)] * 2 + [(3.125, 30)] * 2) * 5))
        waits.reset_mock()
        self.assertEqual(self.compare("--quick")[0], 0)
        waits.assert_not_called()

    def test_other_programs_while_an_engine_runs(self):
        """The PC is quiet right before each start. While LiteRT-LM's first one on the CPU runs, others take 3.2 cores: in two of its
        three runs that count, which moves its number, or in one."""
        self.use(pc, "REPEATS", 0)
        for runs in ((2, 4), (1, 3)):
            with self.subTest(runs=runs):
                self.busy_runs, self.reads = {(3, run): {"quiet": True, "othersCpuPercent": 20.0} for run in runs}, 0
                self.runs_seen.clear()
                code, out, err = self.compare()
                self.assertEqual((code, err), (0, ""), out)
                # Run 1 warms up. Two busy counted runs affect this launch alone.
                self.check_cpu_lead(out, busy_slower=1 not in runs)

    def test_a_round_beside_other_programs_runs_once_more(self):
        """LiteRT-LM's first start on the CPU has others beside it. Its round runs again behind the 12 starts of the task, as 13 and 14,
        and of the two tries the quieter one counts, for both engines."""
        def beside(share, *starts):
            return {(start, run): {"quiet": True, "othersCpuPercent": share} for start in starts for run in (2, 3, 4)}
        for runs, which in ((beside(20.0, 3), "second"), ({**beside(10.0, 3), **beside(20.0, 14)}, "first")):
            with self.subTest(which=which):
                self.busy_runs, self.reads = runs, 0
                self.runs_seen.clear()
                code, out, err = self.compare()
                self.assertEqual((code, err), (0, ""), out)
                self.assertRegex(out, r"\nRounds with other programs beside them: 1\. Run once more, with both engines: 1\.\n\[again\] litert-lm-cpu "
                                      r"on the CPU: long-context.*\n\[again\] llama\.cpp on the CPU: long-context")
                self.assertEqual(out.count(f"\nRan once more: start 1 on {pc.TEXT}, both engines on the CPU. Other programs ran beside it. The "
                                           f"quieter try counts, which was the {which}.\n"), 1)
                self.check_cpu_lead(out, busy_slower=which == "first")
                self.assertIn("| llama.cpp | CPU, 4 threads | 1000.00 | 2.00 | 100.00 | 2.00 | 3 | 0 fail / 16 checked |", out)
                self.assertNotIn("Not counted: ", out)

    def test_rounds_beside_other_programs_run_again_when_all_of_them_fit(self):
        """One that stays takes the order away all the same. A round that does not count at all goes first."""
        def ran(*heard, lost=()):
            busy = [dict(start, beside=True) for start in starts if (start["on"], start["number"]) in heard and start["file"] == "A"]
            busy += [start for start in starts if (start["on"], start["number"]) in lost and start["file"] == "B"]
            with contextlib.redirect_stdout(io.StringIO()) as out:
                again = [(start["on"], start["number"]) for start in pc.turns(starts, busy) if start.get("repeated")]
            self.assertEqual(again[::2], again[1::2])     # both engines
            return again[::2], out.getvalue()
        starts = [{"task": "a", "on": on, "number": number, "file": file} for number in (1, 2, 3) for on in ("GPU", "CPU") for file in "AB"]
        self.assertEqual(ran(("CPU", 1), ("CPU", 3)), ([("CPU", 1), ("CPU", 3)], "Rounds with other programs beside them: 2. Run once more, "
                                                                                 "with both engines: 2.\n"))
        self.assertEqual(ran(("CPU", 1), ("CPU", 2), ("CPU", 3)), ([], ""))
        self.assertEqual(ran(("CPU", 1), ("CPU", 2), ("CPU", 3), ("GPU", 2))[0], [("GPU", 2)])
        self.assertEqual(ran(("CPU", 1), lost=[("GPU", 2)]), ([("GPU", 2), ("CPU", 1)], "Rounds that do not count: 1. Rounds with other programs "
                                                                                       "beside them: 1. Run once more, with both engines: 2.\n"))
        self.assertEqual(ran(("CPU", 1), lost=[("GPU", 1), ("GPU", 2), ("GPU", 3)])[0], [("GPU", 1), ("GPU", 2)])

    def test_a_log_that_is_gone(self):
        """LiteRT-LM put 3 of 312 operations on the GPU, which only its log says. Without the log nobody is called faster, and the end says why."""
        self.environment(STAND_IN_TAKEN_GPU="3 out of 312")
        self.assertIn("On the GPU, no order between LiteRT-LM and llama.cpp (CUDA): LiteRT-LM's GPU path took 3 of the 312 operations",
                      self.compare()[1].replace("llama.cpp: LiteRT", "llama.cpp (CUDA): LiteRT"))
        first, *rest = sorted(self.campaign().glob("litert-lm-gpu-*.log"))
        whole = first.read_text(encoding="utf-8")
        says = "Not all checks passed. The log of {} of LiteRT-LM (GPU) is gone or does not say how much of the model ran there."
        for cut in ("", whole[:whole.index("Replacing")]):      # one log is there, and does not say it
            first.write_text(cut, encoding="utf-8")
            code, out, _ = self.report(self.campaign())
            self.assertEqual((code, self.last(out)), (2, says.format("1 start")), out)
        for log in (first, *rest):
            log.unlink()
        code, out, err = self.report(self.campaign())
        self.assertEqual((code, err), (2, ""), out)
        self.assertNotRegex(out, "On the GPU.* times as fast")
        self.assertRegex(out, "On the CPU.* times as fast")
        self.assertEqual(self.last(out), says.format("6 starts"))

    def test_a_speed_that_does_not_fit_the_length_of_its_run(self):
        self.assertEqual(self.compare()[0], 0)
        self.use(prompt_clock, "CLOCK_ROOM", 0.02)
        for times, code in ((1, 0), (1.3, 2)):
            for path in self.campaign().glob("*.jsonl"):
                records = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
                for record in records:
                    m = record["metrics"]
                    record["conditions"]["runSeconds"] = (m["promptTokenCount"] / m["promptTokensPerSecond"] +
                                                          m["generatedTokenCount"] / m["decodeTokensPerSecond"])
                    if record["runtime"] == "litert-lm-cpu":
                        m["decodeTokensPerSecond"] *= times
                path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
            pc.render_leaderboard._raw_file.cache_clear(), pc.render_leaderboard._second_clock.cache_clear()
            got, out, _ = self.report(self.campaign())
            self.assertEqual(got, code, out)
        # Both tasks were edited. The missing reply time exceeds even the allowance for the prompt in each.
        problem = "its speed at reading the prompt and at writing the answer does not fit the time its runs took, so it is not a result."
        self.assertEqual(self.last(out), f"Not all checks passed. LiteRT-LM (CPU) on the long text: {problem} "
                                         f"LiteRT-LM (CPU) on its own benchmark: {problem}")

    def test_a_long_text_whose_runs_took_a_little_longer(self):
        """LiteRT-LM's runs on a Windows CPU took 0.4 to 0.6 s more than its own times for the prompt and the answer. Its speed stands with a
        mark, in no order, and the command ends with 0. More than a quarter, a run that was too short, and the benchmark stay no result."""
        self.assertEqual(self.compare()[0], 0)
        self.use(prompt_clock, "CLOCK_ROOM", 0.02)
        kept = {path: path.read_text("utf-8") for path in self.campaign().glob("*.jsonl")}
        for task, late, code in (("text", .05, 0), ("text", .08, 0), ("text", .13, 0), ("text", .4, 2), ("text", -.3, 2), ("native", .13, 2)):
            with self.subTest(task=task, late=late):
                for path, text in kept.items():
                    records = [json.loads(line) for line in text.splitlines()]
                    for record in records:
                        mine = late if path.name.startswith(f"litert-lm-cpu-{task}-") else 0
                        m = record["metrics"]
                        prompt, reply = m["promptTokenCount"] / m["promptTokensPerSecond"], m["generatedTokenCount"] / m["decodeTokensPerSecond"]
                        record["conditions"]["runSeconds"] = prompt + reply + mine * max(prompt, reply)
                    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
                for read in (pc.render_leaderboard._raw_file, pc.render_leaderboard._second_clock):
                    read.cache_clear()
                got, out, _ = self.report(self.campaign())
                self.assertEqual(got, code, out)
                self.assertEqual(out.count("(not ranked)"), {.08: 1, .13: 2}.get(late, 0) if task == "text" else 0, out)
                self.assertEqual("so it is not a result." in self.last(out), code == 2, out)
                if late in (.08, .13) and not code:
                    one = r"Its speed can be lower than shown, at reading the prompt by up to 1\d %, so it is"
                    both = r"They can be lower than shown, at reading the prompt by up to 1\d % and at writing the answer by up to 1\d %, so they are"
                    self.assertRegex(self.last(out), r"^Everything was measured\. LiteRT-LM \(CPU\) on the long text: its runs took 0\.\d s longer than its "
                                     rf"speeds account for\. {one if late == .08 else both} in no order\. This does not touch the other numbers\.")
                    self.assertRegex(out, r"On the CPU.* no order at reading the prompt: the speeds of one side do not fit the time its runs took")

    def test_a_report_uses_the_recorded_order_of_the_starts(self):
        code, out, err = self.compare()
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("the engines in turns", out)
        folder = self.campaign()
        for path in folder.glob("llama.cpp-*.jsonl"):
            records = [json.loads(line) for line in path.read_text().splitlines()]
            for record in records:
                record["timestamp"] = "2099" + record["timestamp"][4:]
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
        code, out, err = self.report(folder.name)
        self.assertEqual((code, err), (0, ""), out)
        self.assertNotIn("the engines in turns", out)
        self.assertIn("the starts that count did not take turns", out)
        self.assertNotRegex(out, "On the CPU.*times as fast")

    def test_a_busy_start_runs_once_more(self):
        """The third start, LiteRT-LM's first one on the CPU, begins while WSL works. Its repeat is quiet."""
        self.busy_starts = {3: dict(BUSY, programs=[{"name": "vmmemWSL", "percent": 50.0}])}
        code, out, err = self.compare()
        self.assertEqual((code, err), (0, ""), out)
        self.assertRegex(out, r"Rounds that do not count: 1\. Run once more, with both engines: 1\.\n\[again\] litert-lm-cpu on the "
                              r"CPU: long-context.*\n\[again\] llama\.cpp on the CPU: long-context")
        self.assertIn("| llama.cpp | CPU, 4 threads | 1000.00 | 2.00 | 100.00 | 2.00 | 3 | 0 fail / 16 checked |", out)
        self.assertIn("| litert-lm-cpu | CPU, 4 threads | 400.00 | 2.00 | 50.00 | 2.00 | 3 | 0 fail / 16 checked |", out)
        self.assertEqual(out.count("times as fast as "), 7)
        self.assertIn("Not counted: litert-lm-cpu, long-context-1024-gen256, start 1. The PC was busy before it started "
                      "(processor 61 %, GPU 4 %; most by WSL). It ran once more.", out)
        self.assertIn("`wsl --shutdown` stops it", out)

    def test_a_busy_run_is_repeated(self):
        """The second run of start 3 loses the processor to other programs, and its last one does not."""
        self.busy_runs = {(3, 2): {"quiet": False, "othersCpuPercent": 40.0}}
        code, out, err = self.compare()
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(out.count("[again] "), 2)
        self.assertIn("The PC was busy while it ran (other programs took 40 % of the processor). It ran once more.", out)

    def test_a_start_that_stays_busy_takes_only_its_own_order(self):
        self.busy_starts = {3: BUSY, 13: BUSY}  # its repeat comes behind the 12 starts of the task
        code, out, err = self.compare()
        self.assertEqual(code, 2)
        self.assertEqual((err, self.last(out)), ("", "Not all checks passed. For LiteRT-LM (CPU) on the long text, 2 of the 3 starts count. The "
                                                     "lines under the tables say why. The PC was busy. Close other programs, then type the "
                                                     "compare line again."))
        self.assertIn("| litert-lm-cpu | CPU, 4 threads | 402.00 | 1.00 | 50.25 | 1.00 | 2 | 0 fail / 16 checked |", out)
        self.assertEqual(out.count(self.FEW + "1 more of LiteRT-LM."), 1)
        self.assertEqual(out.count("times as fast as "), 5)
        self.assertIn("start 1. The PC was busy before it started (processor 61 %, GPU 4 %; most by another app). This start is a "
                      "repeat.", out)

    def test_other_programs_during_or_after_a_start(self):
        """Start 3 loses the processor in its first run, which does not count. Start 4 loses it in its third run, and start
        5 ends beside a game."""
        busy = {"quiet": False, "othersCpuPercent": 40.0}
        self.busy_runs = {(3, 1): busy, (4, 3): busy}
        self.busy_starts = {-5: dict(QUIET, gpuPercent=35.0)}
        with patch.object(pc, "REPEATS", 0):
            code, out, err = self.compare()
        self.assertEqual(code, 2)
        self.assertEqual((err, self.last(out)), ("", "Not all checks passed. For llama.cpp (CUDA) on the long text, 2 of the 3 starts count. For "
                                                     "llama.cpp on the long text, 2 of the 3 starts count. The lines under the tables say why. The PC "
                                                     "was busy. Close other programs, then type the compare line again."))
        self.assertEqual(out.count("Not counted: "), 2)
        self.assertIn("Not counted: llama.cpp, long-context-1024-gen256, start 1. The PC was busy while it ran (other "
                      "programs took 40 % of the processor).\n", out)
        self.assertIn("Not counted: llama.cpp-cuda, long-context-1024-gen256, start 2. The PC was busy when it had ended "
                      "(GPU 35 %).\n", out)

    def test_the_pair_that_lacks_fewest_starts_is_repeated_first(self):
        starts = [{"task": task, "on": on, "number": number, "file": file} for task, on, number, file in
                  (("a", "CPU", 1, "A"), ("a", "CPU", 1, "B"), ("a", "GPU", 2, "B"), ("a", "GPU", 2, "A"),
                   ("a", "CPU", 2, "B"), ("a", "CPU", 2, "A"), ("b", "GPU", 1, "A"))]
        busy, ran = [], []

        def run():
            for start in pc.turns(starts, busy):
                ran.append(start)
                if start["task"] == "a" and start["file"] == "A" and not start.get("repeated"):
                    busy.append(start)
        quiet(run)
        self.assertEqual(ran, starts[:6] + [dict(start, repeated=True) for start in starts[2:4] + starts[:2]] + starts[6:])

    def test_one_fast_run_does_not_move_the_number(self):
        os.environ["STAND_IN_THIRD"] = "1.14"
        self.addCleanup(os.environ.pop, "STAND_IN_THIRD", None)
        code, out, err = self.compare("--quick")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("| llama.cpp | CPU, 4 threads | 990.00 | - | 99.00 | - | 1 |", out)

    def test_room_for_the_cpu_weights_only_when_missing(self):
        with patch.object(pc.cpu_weights.shutil, "disk_usage", return_value=types.SimpleNamespace(free=1)):
            self.assertIn("one extra start", self.compare("--dry-run")[1])
            self.assertIn("CPU weight cache", self.compare("--quick", cached=False)[2])
            with patch.object(pc.cpu_weights, "missing", return_value=False):
                self.assertNotIn("one extra start", self.compare("--dry-run")[1])

    def test_a_build_has_to_fit_in_the_minutes_too(self):
        with patch.object(pc.run_linux_cpu, "start_seconds", return_value=61):
            code, out, _ = self.compare("--minutes", "1", "--quick", cached=False)
        self.assertNotIn("[weight cache]", out)
        self.assertIn("8 of 8 starts did not run", out)
        self.assertEqual(code, 2)

    def test_the_cache_is_written_before_the_first_turn(self):
        # Exercise the package and both report readers even on hosts without a loopback socket.
        with patch.object(pc, "llama_runs", side_effect=ValueError("server unavailable")):
            code, out, err = self.compare("--quick", cached=False)
        self.assertEqual((code, err), (2, ""), out)
        self.assertIn("| litert-lm-cpu | CPU, 4 threads | 495.00 | - | 49.50 | - | 1 |", out)
        self.assertIn(pc.cpu_weights.NOTE, out)
        self.assertLess(out.index("[weight cache]"), out.index("[1/8]"))
        records = [json.loads(line) for path in self.campaign().glob("*.jsonl") for line in path.read_text().splitlines()]
        cpu = [r for r in records if r["runtime"] == pc.LITERT_CPU]
        self.assertEqual(len(cpu), 12)
        for r in cpu:
            built = r["conditions"]["start"] == 0
            self.assertIs(r["metrics"]["firstEver"], built)
            self.assertEqual(r["conditions"]["engineCache"], {"xnnpackWeightCache": "built" if built else "loaded", "gpuCache": "absent"})
        self.assertFalse(any("engineCache" in r["conditions"] for r in records if r not in cpu))
        self.assertIn(pc.cpu_weights.NOTE, self.report(self.campaign().name)[1])

    def test_the_time_is_up(self):
        """Start 18 would end too late. The first task has all its starts, and the rows of the second say what they lack."""
        calls = iter(range(1, 100))
        with patch.object(pc, "in_time", side_effect=lambda *_: next(calls) < 18):
            code, out, err = self.compare("--minutes", "30")
        self.assertEqual(code, 2)
        self.assertIn("The time is up: 7 of 24 starts did not run.", out)
        self.assertEqual(out.count("times as fast as "), 3)  # the prompts on the GPU are within 5 %
        self.assertIn("Not run, the time was up: litert-lm-gpu, native-benchmark-1024x256, start 2, 3.", out)
        self.assertIn("Not run, the time was up: llama.cpp-cuda, native-benchmark-1024x256, start 3.", out)
        self.assertIn(self.FEW + "2 more of LiteRT-LM and 2 more of llama.cpp.", out)
        self.assertEqual(err, "")
        self.assertRegex(self.last(out), r"^Not all checks passed\. For LiteRT-LM \(GPU\) on its own benchmark, 1 of the 3 starts count\. "
                                         r"For llama\.cpp \(CUDA\) .*, 1 of the 3 starts count\. The lines under the tables say why\.$")
        self.assertEqual(self.report(self.campaign().name)[0], 2)

    def test_what_fits_into_the_time(self):
        took = {"llama.cpp": [12, 30, 11], "litert-lm-cpu": [60, 20]}
        self.assertTrue(pc.in_time(None, 1e9, took, "llama.cpp"))
        self.assertTrue(pc.in_time(100, 100, {}, "llama.cpp"))
        for runtime, now, fits in (("llama.cpp", 70, True), ("llama.cpp", 71, False), ("litert-lm-cpu", 41, False),
                                   ("litert-lm-gpu", 41, False), ("litert-lm-gpu", 40, True)):
            self.assertEqual(pc.in_time(100, now, took, runtime), fits)

    def test_quick_names_no_faster_engine(self):
        clock = self.use(pc, "check_clock", wraps=pc.check_clock)
        code, out, err = self.compare("--quick")
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual([0 < call.args[1] < 60 for call in clock.call_args_list], [True] * 24)
        self.assertIn("8 starts: each line above once. A start runs its task 4 times. " + compare_starts.NUMBER, out)
        self.assertIn("| llama.cpp | CPU, 4 threads | 990.00 | - | 99.00 | - | 1 | no text |", out)
        self.assertEqual(out.count(compare_starts.ONE_START + "\n"), 3)     # under each table and at the end
        self.assertEqual(self.last(out), "All checks passed. " + compare_starts.ONE_START)
        self.assertNotRegex(out, "times as fast|neither|no order")
        code, again, _ = self.report(self.campaign().name)
        self.assertEqual(code, 0)
        self.assertIn(again.strip(), out)

    def test_a_comparison_from_before_has_one_start(self):
        self.compare("--quick")
        path = self.campaign() / "compare.json"
        manifest = json.loads(path.read_text("utf-8"))
        for name in ("starts", "not_run"):
            del manifest[name]
        path.write_text(json.dumps(manifest), "utf-8")
        for record in path.parent.glob("*.jsonl"):
            rows = [json.loads(line) for line in record.read_text("utf-8").splitlines()]
            for row in rows:
                for name in ("start", "starts", "repeated", "hostAfter"):
                    del row["conditions"][name]
            record.write_text("".join(json.dumps(row) + "\n" for row in rows), "utf-8")
        code, out, err = self.report(path.parent.name)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(out.count(compare_starts.ONE_START), 3)

    def test_an_unknown_load_names_no_faster_engine(self):
        self.load, self.others = {}, {"quiet": None, "othersCpuPercent": None}
        code, out, _ = self.compare()
        self.assertEqual(code, 0, out)
        self.assertIn("| llama.cpp | CPU, 4 threads | 1000.00 |", out)
        self.assertNotIn("times as fast", out)
        self.assertIn("no order between LiteRT-LM and llama.cpp: nobody could tell whether the PC was busy.", out)
        self.assertEqual(self.last(out), "Everything was measured. How busy the PC was could not be read for 24 of 24 starts.")
        self.assertEqual(out.count(", start 1, 2, 3. How busy the PC was could not be read, so this row has no order."), 8)

    def test_one_start_that_nobody_could_judge(self):
        """No read before start 3, LiteRT-LM's on the CPU, nor of its runs. No read of the GPU's load in all the others."""
        self.load = dict(QUIET, gpuPercent=None)
        self.busy_starts = {3: {}}
        self.busy_runs = {(3, run): {"quiet": None, "othersCpuPercent": None} for run in (1, 2, 3, 4)}
        code, out, _ = self.compare()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("On the GPU, no order between LiteRT-LM and llama.cpp: nobody could tell whether the "
                                   "PC was busy."), 2)
        self.assertEqual(out.count("On the CPU, no order between LiteRT-LM and llama.cpp: nobody could tell"), 1)
        self.assertEqual(out.count("times as fast as "), 2)
        self.assertEqual(out.count("Not known: "), 5)  # the four rows on the GPU and that start

    def test_a_run_that_nobody_read(self):
        """The read before start 3 was quiet. What others did while its second run ran is not in the records."""
        self.busy_runs = {(3, 2): None}
        code, out, _ = self.compare()
        self.assertEqual(code, 0, out)
        self.assertIn("Not known: litert-lm-cpu, long-context-1024-gen256, start 1. How busy the PC was could not be read, so "
                      "this row has no order.\n", out)
        self.assertEqual(out.count("On the CPU, no order between LiteRT-LM and llama.cpp: nobody could tell"), 1)
        self.assertEqual((out.count("Not known: "), out.count("times as fast as ")), (1, 5))

    def test_a_model_file_that_changes_leaves_no_result(self):
        real, launch = pc.model_path, pc.llama_runs
        moved = []

        def runs(*args):
            moved.append(1)
            return launch(*args)
        with patch.object(pc, "llama_runs", side_effect=runs), \
                patch.object(pc, "model_path", side_effect=lambda file: real(file).with_name("new") if moved else real(file)):
            code, out, err = self.compare("--quick")
        self.assertEqual(code, 2)
        self.assertIn("a model file changed while it was measured, so there is no result", err)
        self.assertNotIn("| Runtime |", out)
        code, out, err = self.report(self.campaign().name)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("a model file changed while it was measured", err)

    def test_a_dry_run_measures_nothing(self):
        code, out, _ = self.compare("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("24 starts: each line above 3 times, the engines in turns. A start runs its task 4 times. " + compare_starts.NUMBER,
                      out)
        self.assertFalse((self.home / ".cache").exists())

    def test_what_is_missing_is_one_command(self):
        with patch.object(compare, "published_source", return_value=None):
            code, _, err = self.compare()
        self.assertEqual(code, 2)
        self.assertIn("Run .\\bench.cmd compare Qwen/Qwen3-0.6B --set w4 --threads 4 --fetch", err)
        del self.engines[engines.LITERT]
        code, _, err = self.compare()
        self.assertEqual((code, err), (2, "compare: the programs are not here yet: run .\\bench.cmd setup windows, then "
                                          "this command again\n"))

    def test_a_model_that_does_not_fit_is_refused(self):
        with patch.object(windows_pc, "memory", return_value=(1500, 1500)):
            code, _, err = self.compare()
        self.assertEqual(code, 2)
        self.assertIn("more than 60% of this PC's memory", err)

    def test_fetch(self):
        with patch.object(compare, "published_source", return_value=None), \
                patch.object(compare, "fetch_published") as get:
            code, out, _ = self.compare("--fetch", threads=None)
            self.assertEqual((code, get.call_count), (0, 2))
            self.assertIn("Next, measure: .\\bench.cmd compare Qwen/Qwen3-0.6B --set w4\nAdd --threads ", out)
            self.assertNotIn("Add --threads", self.compare("--fetch", threads=4)[1])
            get.side_effect = URLError("no route")
            code, _, err = self.compare("--fetch", threads=None)
        self.assertEqual(code, 2)
        self.assertIn("(no route): check the network, then run .\\bench.cmd compare Qwen/Qwen3-0.6B --set w4 --fetch", err)

    def test_ctrl_c(self):
        """In the third round of the first task: what is there can still be read, and names no order."""
        real, asked = pc.litert_runs, []

        def runs(*args):
            asked.append(1)
            if len(asked) == 5:
                raise KeyboardInterrupt
            return real(*args)
        with patch.object(pc, "litert_runs", side_effect=runs):
            code, _, err = self.compare()
        self.assertEqual(code, 130)
        name = self.campaign().name
        self.assertIn("compare: stopped.", err)
        self.assertIn(f"To see it: .\\bench.cmd compare --report {name}\n", err)
        code, out, err = self.report(name)
        self.assertEqual(code, 2)
        self.assertEqual(err, "")
        self.assertRegex(self.last(out), r"^Not all checks passed\. For LiteRT-LM \(GPU\) on the long text, 2 of the 3 starts count\..* "
                                         r"LiteRT-LM \(GPU\) has no speed on its own benchmark: the measurement did not finish\.")
        self.assertIn(f"| llama.cpp-cuda | {NVIDIA} | 3980.00 | 1.01 | 398.00 | 1.01 | 2 | 0 fail / 8 checked |", out)
        self.assertEqual(out.count("no number: it did not run"), 4)
        self.assertNotIn("times as fast", out)

    def test_the_paths_fit_into_windows(self):
        """C:\\Users\\<20 letters>\\.cache\\... of the longest model name stays below 260 letters."""
        self.choose.side_effect = lambda args, model=self.choose(None)[0], files=self.choose(None)[1]: (
            dict(model, id="a-model-with-a-very-long-name-that-goes-on-1.5b-instruct"), files)
        self.assertEqual(self.compare("--quick")[0], 0)
        longest = max(len(str(path.relative_to(self.home))) for path in self.campaign().rglob("*"))
        self.assertLess(len("C:\\Users\\") + 20 + 1 + longest + 10, 260)


class OrderTest(unittest.TestCase):
    """When one engine may be called faster."""

    def side(self, runtime, speeds, ms=100, known=True, tokens=1024, places=None):
        bits = {"groups": {"body": {"width": "4"}}}
        return compare_starts.Side(runtime, [{"prompt_tokens": str(tokens), "gen_tokens": "256", "prefill_tps": str(speed), "decode_tps":
                                  str(speed), "ttft_ms": str(ms)} for speed in speeds], "", {"bits": bits}, known,
                                   places or ((0, 3, 4) if runtime.startswith("litert") else (1, 2, 5)))

    def test_the_number_of_a_start(self):
        """The median of the runs that count, which takes all of them."""
        runs = {n: {"prefill_tps": str(10 * speed), "decode_tps": str(speed), "ttft_ms": "", "text_check": check, "run_flags": ""}
                for n, speed, check in ((1, 453, ""), (2, 420, ""), (3, 477, "PASS"), (4, 452, "PASS"))}
        row = compare_starts.start_row(runs)
        self.assertEqual((float(row["prefill_tps"]), float(row["decode_tps"]), row["ttft_ms"]), (4520, 452, ""))
        self.assertIsNone(compare_starts.start_row({number: runs[number] for number in (1, 2, 3)}))
        self.assertIsNone(compare_starts.start_row({n: dict(r, first_ever="True") for n, r in runs.items()}))
        runs[3]["text_check"] = "FAIL empty"
        self.assertIsNone(compare_starts.start_row(runs))
        shares = [{"hostDuring": {"quiet": quiet, "othersCpuPercent": share}} for quiet, share in
                  ((True, 3.0), (False, 41.0), (None, None), (True, 9.0))]
        self.assertEqual([pc.busiest(shares[n:]) for n in range(4)], [shares[1], shares[1], shares[2], shares[3]])
        self.assertIsNone(windows_pc.busy(dict(shares[2], hostBefore={"quiet": True})))

    def test_a_clock_in_the_wrong_unit(self):
        """1024 tokens at 250 and 256 at 32 tokens a second are 12.1 seconds."""
        run = {"promptTokenCount": 1024, "generatedTokenCount": 256, "promptTokensPerSecond": 250.0, "decodeTokensPerSecond": 32.0}
        for seconds in (12.1, 14, 8.5):
            compare_starts.check_clock(run, seconds)
        for prompt, answer in ((2, 2), (2, 1), (1, 2), (4, 4), (4, 1), (1, 4), (1000, 1000), (1000, 1), (1, 1000), (1 / 2, 1 / 2),
                               (1 / 4, 1 / 4), (1, 1 / 4), (1 / 1000, 1)):
            wrong = dict(run, promptTokensPerSecond=250 * prompt, decodeTokensPerSecond=32 * answer)
            with self.subTest(prompt=prompt, answer=answer), self.assertRaisesRegex(ValueError, "and the run took 12.100 s"):
                compare_starts.check_clock(wrong, 12.1)

    def test_an_engine_that_still_climbs_in_each_start(self):
        """The middle one of its runs is not its speed."""
        steady, climbs = ([{run: {"prefill_tps": "500", "decode_tps": str(speed)} for run, speed in zip(compare_starts.COUNTED, speeds)}] * 3
                          for speeds in ((30, 30, 30), (24, 27, 30)))
        litert = self.side("litert-lm-cpu", (30, 30, 30))._replace(launches=steady)
        llama = self.side("llama.cpp", (27, 27, 27))
        self.assertIsNone(compare_starts.no_order(litert, llama._replace(launches=steady)))
        self.assertEqual(compare_starts.no_order(litert, llama._replace(launches=climbs)),
                         "llama.cpp still gets faster from run to run at writing the answer, in each of its starts")
        self.assertIsNone(compare_starts.no_order(self.side("litert-lm-cpu", (60, 60, 60)), llama._replace(launches=climbs)))     # behind to the end

    def test_the_last_runs_of_both_sides_on_the_clock_of_the_order(self):
        """Up to the first token LiteRT-LM reads slower than its own prompt speed says, and two engines can move at once."""
        def ran(runtime, prompts, replies=(30, 30, 30), step=0):
            rows = [{"prompt_tokens": "20", "gen_tokens": "256", "prefill_tps": str(prompt), "decode_tps": str(reply),
                     "ttft_ms": str(20000 / prompt + step)} for prompt, reply in zip(prompts, replies)]
            middle = {name: str(statistics.median(float(row[name]) for row in rows)) for name in rows[0]}
            return self.side(runtime, (1, 1, 1))._replace(runs=[middle] * 3, launches=[dict(zip(compare_starts.COUNTED, rows))] * 3)

        # its own clock says 600, 660 and 720 tokens a second, up to the first token it is 375, 397 and 419
        reads = "LiteRT-LM still gets faster from run to run at reading the prompt, in each of its starts"
        self.assertEqual(compare_starts.unsteady(ran("litert-lm-cpu", (600, 660, 720), step=20), ran("llama.cpp", (430,) * 3)), reads)
        self.assertIsNone(compare_starts.unsteady(ran("litert-lm-cpu", (600, 660, 720), step=20), ran("llama.cpp", (480,) * 3)))
        flat = (500, 500, 500)
        ahead, behind = ran("litert-lm-cpu", flat, (110, 104, 98)), ran("llama.cpp", flat, (84, 90, 96))
        self.assertIn("still gets slower from run to run at writing the answer", compare_starts.unsteady(ahead, behind))
        both = ran("litert-lm-cpu", flat, (24, 27, 33)), ran("llama.cpp", flat, (20, 22.5, 26.5))
        self.assertIsNone(compare_starts.unsteady(*both))     # both climb, and the last runs say the same

    def test_what_leaves_no_order(self):
        good = self.side("llama.cpp", (1, 2, 3))
        self.assertIsNone(compare_starts.no_order(good, self.side("litert-lm-cpu", (1, 2, 3), tokens=1034)))
        for tokens in (1035, 1100):
            self.assertIn(f"their prompts are 1024 and {tokens} tokens long",
                          compare_starts.no_order(good, self.side("litert-lm-cpu", (1, 2, 3), tokens=tokens)))
        for other, why in ((self.side("litert-lm-cpu", (1, 2, 3), known=False), "nobody could tell"),
                           (self.side("litert-lm-cpu", (1, 2)), "too few starts. An order needs 3 of each engine that count: 1 more of LiteRT-LM"),
                           (self.side("litert-lm-cpu", (1, 2, 3), places=(0, 3, 12)), "did not take turns"),
                           (self.side("litert-lm-cpu", (1, 2, 3), tokens=1200), "their prompts are 1024 and 1200 tokens long")):
            self.assertIn(why, compare_starts.no_order(good, other))
            self.assertIn(why, compare_starts.no_order(other, good))

    def test_start_places_need_distinct_readable_times(self):
        times = {1: {1: "2026-01-01T10:00:00Z"}, 2: {1: "2026-01-01T11:00:00+02:00"}}
        self.assertEqual(compare_starts.start_places(times), {1: 1, 2: 0})
        for bad in (None, "", "2026-01-01", "not a time", "2026-01-01T09:00:00Z"):
            times[1][1] = bad
            self.assertIsNone(compare_starts.start_places(times)[1])

    def test_the_starts_that_count_took_turns(self):
        for one, other, right in (((0, 3, 4), (1, 2, 5), True), ((3, 4, 12), (13, 2, 5), True),  # round 1 ran again as 12 and 13
                                  ((3, 4, 12), (1, 2, 5), False), ((0, 2, 4), (1, 3, 5), False), ((0, 1, 2), (3, 4, 5), False),
                                  ((0, None, 4), (1, 2, 5), False)):
            sides = (self.side("llama.cpp", (1, 2, 3), places=places) for places in (one, other))
            self.assertIs(compare_starts.took_turns(*sides), right)


class ChoiceTest(Temporary):
    def test_no_network_and_a_model_outside_the_list(self):
        with patch.object(compare.model_list, "add", side_effect=URLError(OSError(101, "Network is unreachable"))), \
                self.assertRaisesRegex(ValueError, "org/new-model: it is not in this repository's list, .* did not answer "
                                                   r"\(\[Errno 101\] Network is unreachable\)"):
            compare.resolve_model("org/new-model")

    def test_the_published_files(self):
        args = types.SimpleNamespace(model="Qwen/Qwen3-0.6B", set="w4", file=[])
        (model, files), said = quiet(pc.choose_files, args)
        self.assertEqual((model["base"], [file["runtime"] for file in files]), ("Qwen/Qwen3-0.6B", ["litert-lm", "llama.cpp"]))
        self.assertTrue(all(file["model_id"] for file in files))
        self.assertIn("mlx-swift: does not run on Windows; left out", said)

    def test_a_file_made_for_one_context(self):
        args = types.SimpleNamespace(model="Qwen/Qwen3-0.6B", set="w4", file=[])
        with patch.object(run_linux_cpu, "fixed_context", return_value=4096):
            (_, files), _ = quiet(pc.choose_files, args)
        self.assertEqual([file.get("fixed_context") for file in files], [4096, None])
        starts, *_ = pc.plan_starts({}, {"gpus": []}, 1, None, pc.fixed_for(files))
        self.assertEqual({pc.context_of(start) for start in starts}, {4096})
        with patch.object(run_linux_cpu, "fixed_context", return_value=1024), self.assertRaisesRegex(
                ValueError, "LiteRT-LM's file is made for 1,024 tokens, and a run needs 1,280"):
            quiet(pc.choose_files, args)

    def test_a_file_of_ones_own_is_named_without_its_folder(self):
        path = str(self.temp / "someone" / "x.gguf")
        args = types.SimpleNamespace(model="Qwen/Qwen3-0.6B", set="w4", file=[])
        real = compare.select_files
        with patch.object(compare, "select_files", side_effect=lambda *a: [
                dict(file, local=path, ref=path) if file["runtime"] == "llama.cpp" else file for file in real(*a)]):
            (_, files), said = quiet(pc.choose_files, args)
        self.assertIn("x.gguf", [file["ref"] for file in files])
        self.assertNotIn("someone", said)

    def test_two_files_of_one_engine(self):
        args = types.SimpleNamespace(model="Qwen/Qwen3-0.6B", set="w4", file=["llama.cpp=new.gguf", "llama.cpp=old.gguf"])
        with patch.object(compare, "overrides", return_value={"llama.cpp": [{"file": "new.gguf"}, {"file": "old.gguf"}]}), \
                self.assertRaisesRegex(ValueError, r"^--file names two files for llama\.cpp\. On a Windows PC a comparison takes one file of an engine$"):
            quiet(pc.choose_files, args)

    def test_one_file_is_no_comparison(self):
        args = types.SimpleNamespace(model="Qwen/Qwen3-0.6B", set="w4", file=[])
        with patch.object(pc, "RUNTIMES", {"litert-lm": "LiteRT-LM"}), \
                self.assertRaisesRegex(ValueError, "at least two runtime files are needed for a comparison"):
            quiet(pc.choose_files, args)

    def test_a_report_of_an_earlier_comparison_takes_no_threads(self):
        for count in ("8", "0"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as end:
                compare.main(["--report", str(self.temp), "--threads", count])
            self.assertEqual(end.exception.code, 2)
            self.assertIn("--report takes one folder", err.getvalue())

    def test_the_command_is_the_one_to_type(self):
        args = types.SimpleNamespace(model="a/b", set="w8", file=["llama.cpp=C:\\my models\\x.gguf"], quick=True,
                                     threads=8)
        self.assertEqual(pc.command_line(args, "--fetch"),
                         '.\\bench.cmd compare a/b --set w8 --file "llama.cpp=C:\\my models\\x.gguf" --quick --threads 8 --fetch')

    def test_only_on_windows(self):
        err = io.StringIO()
        with patch.object(windows_pc, "here", return_value=False), contextlib.redirect_stderr(err):
            self.assertEqual(compare.main(["Qwen/Qwen3-0.6B", "--device", "windows"]), 2)
        self.assertIn("type this on the Windows PC itself", err.getvalue())
        with contextlib.redirect_stderr(err):
            self.assertEqual(compare.main(["Qwen/Qwen3-0.6B", "--device", "s26", "--quick"]), 2)
        self.assertIn("--quick is not available on Android", err.getvalue())
        with contextlib.redirect_stderr(err):
            self.assertEqual(compare.main(["Qwen/Qwen3-0.6B", "--device", "linux-cpu", "--minutes", "5"]), 2)
        self.assertIn("--minutes is for a Windows PC", err.getvalue())
        with contextlib.redirect_stderr(err):
            self.assertEqual(compare.main(["Qwen/Qwen3-0.6B", "--device", "linux-cpu", "--threads", "5"]), 2)
        self.assertIn("--threads is for a Windows PC", err.getvalue())

    def test_words_that_do_nothing_on_windows(self):
        for word in ("--now", "--verbose"):
            err = io.StringIO()
            with patch.object(windows_pc, "here", return_value=True), contextlib.redirect_stderr(err):
                self.assertEqual(compare.main(["Qwen/Qwen3-0.6B", "--device", "windows", word]), 2)
            self.assertIn(f"{word} is not for a Windows PC: ", err.getvalue())

    def test_the_help_shows_the_command_of_windows(self):
        for main in (compare.main, bench_setup.main):
            out = io.StringIO()
            with patch.object(sys, "platform", "win32"), contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
                main(["--help"])
            self.assertIn("usage: .\\bench.cmd ", out.getvalue())
            self.assertNotIn("./bench", out.getvalue())

    def test_gpu_names(self):
        for name, listed, same in ((NVIDIA, NVIDIA, True), ("AMD Radeon 780M Graphics", "AMD Radeon(TM) 780M Graphics", True),
                                   (INTEL, NVIDIA, False)):
            self.assertEqual(pc.same_gpu(name, engines.Device("X0", listed, 0, 0)), same)


class EvidenceTest(Temporary):
    GPU = ("I0000 00:00:1.2 1 environment.cc:559] Selected adapter: {}\n"
           "VERBOSE: Replacing 436 out of 436 node(s) with delegate ({}) node, yielding 1 partitions for subgraph 2 (decode).\n")

    def test_the_graph_that_writes_the_answer(self):
        """Gemma 4 E2B on the GPU: two small graphs look up its embeddings on the CPU, and the log can name them first."""
        line = "VERBOSE: Replacing {} out of {} node(s) with delegate ({}) node, yielding 2 partitions for subgraph {} ({}).\n"
        small = line.format(2, 5, "TfLiteXNNPackDelegate", 0, "decode_embedder") + line.format(3, 5, "TfLiteXNNPackDelegate", 0, "decode_per_layer_embedder")
        log = self.temp / "x.log"
        for text, taken in ((small + self.GPU.format("x", "LITERT_WEBGPU"), {"LITERT_WEBGPU": (436, 436)}), (small, {}),
                            (small + self.GPU.format("x", "YNNPackDelegate"), {"YNNPACK": (436, 436)})):
            log.write_text(text, encoding="utf-8")
            self.assertEqual((pc.taken_by(log), pc.not_comparable(log)), (taken, None))

    def test_the_context_in_the_log(self):
        named = "config[0]: magic_number={}, target_number={}, signature_prefix=null\n"
        shorter = "W0000 max_num_tokens (2048) is larger than what the static model supports (1280). Using 1280.\n"
        for log, made in ((named.format(32771, 2048), 2048), (named.format(32771, 4096), 4096), ("nothing of it\n", None),
                          (named.format(64, 1024) + named.format(32771, 2048), 2048), (named.format(64, 2048) + shorter, 1280)):
            self.assertEqual(pc.run_linux_cpu.made_context(log)[0], made, log)

    def test_each_run_has_its_own_share_of_the_processor(self):
        """LiteRT-LM's process prints what the processor did in each of its runs. In the third one others took 40 %."""
        script, model = self.temp / "instrument.py", self.temp / "m.litertlm"
        script.write_text('import json\nprint("""' + self.GPU.format("x", "TfLiteXNNPackDelegate") + '""")\n' + """
for number, used in enumerate((10, 20, 50, 30)):
    print("LITERTLM_RUN " + json.dumps({"last_prefill_token_count": 1024, "last_prefill_tokens_per_second": 9.0,
        "last_decode_token_count": 256, "last_decode_tokens_per_second": 9.0, "time_to_first_token_in_second": 1.0,
        "seconds": 142.0, "processor": [[100 * number, 0, 0], [100 * number + 100, used, 10]]}))
""")
        model.write_bytes(b"x")
        engine = stand_in_engines(self.temp / "engines")[engines.LITERT]
        start, gate = {"on": "CPU", "task": pc.NATIVE, "weights": self.temp}, types.SimpleNamespace(wait=lambda: {"quiet": True})
        with patch.object(run_linux_cpu, "INSTRUMENT", script):
            runs, texts = pc.litert_runs(engine, model, start, None, self.temp / "x.log", gate)
        self.assertEqual((texts, runs[0][2]["runSeconds"]), ("it printed no answers", 142.0))
        self.assertEqual([how["hostDuring"]["othersCpuPercent"] for _, _, how in runs], [0.0, 10.0, 40.0, 20.0])
        self.assertEqual(windows_pc.busy(pc.busiest([runs[number - 1][2] for number in pc.COUNTED])),
                         "while it ran (other programs took 40 % of the processor)")

    def test_a_gpu_start(self):
        kept = pc.litert_device(self.GPU.format(f"{NVIDIA}, vendor=nvidia, adapterType=Discrete GPU", "LITERT_WEBGPU"), {"on": "GPU"})
        self.assertEqual(kept["gpuName"], NVIDIA)

    def test_a_gpu_start_that_ran_on_the_cpu_is_refused(self):
        with self.assertRaisesRegex(ValueError, "did not run on the GPU: a signature on TfLiteXNNPackDelegate"):
            pc.litert_device(self.GPU.format(f"{NVIDIA}, adapterType=Discrete GPU", "TfLiteXNNPackDelegate"), {"on": "GPU"})
        with self.assertRaisesRegex(ValueError, "named no GPU"):
            pc.litert_device("nothing\n", {"on": "GPU"})

    def test_the_cpu_library_is_the_one_of_the_log(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "x.log"
            log.write_text(self.GPU.format("x", "TfLiteXNNPackDelegate"))
            self.assertEqual(pc.cpu_libraries(log), "LiteRT-LM on the CPU ran XNNPACK. In the log's count for writing the "
                                                    "answer, XNNPACK took 436 of the 436 operations.")
            log.write_text("nothing\n")
            self.assertIsNone(pc.cpu_libraries(log))

    def test_a_server_that_kept_layers_on_the_cpu_is_refused(self):
        device = engines.Device("Vulkan0", INTEL, 0, 0)
        log = ("0.01 I llama_prepare_model_devices: using device Vulkan0 (Intel) (0000) - 1 MiB free\n"
               "0.01 I load_tensors: Vulkan0 model buffer size = 300.00 MiB\n0.01 I load_tensors: offloaded {}/29 layers to GPU\n")
        self.assertEqual(pc.llama_evidence(log.format(29), {"on": "GPU"}, device)["ggmlDevice"], "Vulkan0")
        with self.assertRaisesRegex(ValueError, "did not put the whole model on"):
            pc.llama_evidence(log.format(20), {"on": "GPU"}, device)


class InstrumentTest(Temporary):
    def test_threads_for_reading_and_writing(self):
        log = "0.00.018 I cmn  common_param: system_info: n_threads = {} (n_threads_batch = {}) / 16 | CPU : SSE3 = 1 |\n"
        self.assertEqual(pc.llama_evidence(log.format(8, 8), {"on": "CPU"}, None), {"threads": 8})
        self.assertEqual(pc.llama_evidence(log.format(8, 16), {"on": "CPU"}, None), {"threads": None})
        self.assertEqual(pc.llama_evidence("nothing", {"on": "CPU"}, None), {"threads": None})
        for text, words in ((log.format(8, 16), "8 and 16"), ("nothing", "an unknown number of")):
            with self.assertRaisesRegex(ValueError, f"llama.cpp ran with {words} threads, not 8"):
                pc.llama_evidence(text, {"on": "CPU", "threads": 8}, None)

    def test_backend_and_threads(self):
        """The Linux route's call is as before; a GPU start names the GPU and no threads."""
        (self.temp / "litert_lm.py").write_text(
            "import dataclasses, types\nLogSeverity = types.SimpleNamespace(VERBOSE=0)\n"
            "set_min_log_severity = lambda level: None\n"
            "SpeculativeDecodingMode = types.SimpleNamespace(OFF='off')\nSpeculativeDecodingConfig = lambda mode: mode\n"
            "interfaces = types.SimpleNamespace(CPU=lambda thread_count: ('cpu', thread_count), GPU=lambda: ('gpu',))\n"
            "def Benchmark(model, backend, **rest):\n    print(backend)\n    raise SystemExit(0)\n")
        for flags, seen in ((["--threads", "3"], "('cpu', 3)"), ([], "('cpu', None)"), (["--backend", "gpu"], "('gpu',)")):
            ran = subprocess.run([sys.executable, str(run_linux_cpu.INSTRUMENT), "--model", "m", "--context", "1", "--prefill",
                                  "1", "--decode", "1", "--runs", "1", "--cache-dir", "weights", *flags], capture_output=True, text=True,
                                 env=dict(os.environ, PYTHONPATH=str(self.temp)))
            self.assertEqual(ran.stdout.strip(), seen, ran.stderr)


class CheckoutTest(Temporary):
    """What `bench` does before a script runs. The first command after `git clone --sparse`: the scripts come with it."""

    @unittest.skipIf(os.name == "nt", "here the commands would do their work")
    def test_the_commands_pass_through_bench(self):
        """`bench` sees Windows; the script behind it sees this computer, and its own first words show that it was reached."""
        as_windows = ("import argparse, csv, datetime, glob, os, runpy, shlex, shutil, signal, subprocess, sys, tempfile, time\n"
                      "sys.platform, shutil.which = 'win32', lambda *_: None\ndel sys.argv[0]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
        for words, code, said in ((["setup", "windows"], 2, "setup: This is not a Windows PC."),
                                  (["compare", "--list", "--device", "windows"], 0, "models can be compared on this Windows PC"),
                                  (["compare", "Qwen/Qwen3-0.6B", "--device", "windows"], 2, "compare: windows: type this on the Windows PC itself")):
            ran = subprocess.run([sys.executable, "-c", as_windows, str(REPO / "bench"), *words], capture_output=True, text=True, cwd=self.temp)
            self.assertEqual((ran.returncode, said in ran.stdout + ran.stderr), (code, True), (words, ran.stdout[-500:], ran.stderr[-500:]))

    def git(self, *args, cwd):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args], cwd=cwd, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @unittest.skipUnless(shutil.which("git"), "no git here")
    def test_a_sparse_clone_completes_itself(self):
        full, small = self.temp / "full", self.temp / "small \u7528"
        for name in ("scripts", "results/raw/2099-01-01-a-mac", "results/summary", "docs"):
            (full / name).mkdir(parents=True)
            (full / name / "file.txt").write_text("x")
        shutil.copy(REPO / "bench", full / "bench")
        (full / "scripts/bench_setup.py").write_text("print('setup runs')\n")
        self.git("init", "-q", cwd=full)
        self.git("add", ".", cwd=full)
        self.git("commit", "-q", "-m", "x", cwd=full)
        self.git("clone", "-q", "--depth", "1", "--sparse", full.as_uri(), str(small), cwd=self.temp)
        self.assertFalse((small / "scripts").exists())
        for told in (True, False):
            ran = subprocess.run([sys.executable, str(small / "bench"), "setup", "windows"], capture_output=True, text=True)
            self.assertEqual((ran.returncode, "Getting the rest of this checkout" in ran.stdout), (0, told), ran.stderr)
            self.assertIn("setup runs", ran.stdout)
        self.assertTrue((small / "docs/file.txt").is_file())
        self.assertFalse((small / "results/raw").exists())


class CommandFileTest(Temporary):
    def test_bench_cmd(self):
        data = (REPO / "bench.cmd").read_bytes()
        text = data.decode("ascii")  # cmd.exe reads it in the console's code page, whatever that is
        self.assertIn("bench.cmd text eol=crlf", (REPO / ".gitattributes").read_text())
        labels = set(re.findall(r"^:(\w+)", text, re.M))
        self.assertEqual(set(re.findall(r"goto (\w+)", text)), labels)
        self.assertEqual(re.findall(r"sys.version_info < \((\d+), (\d+)\)", text), [tuple(map(str, engines.MIN_PYTHON))])
        self.assertEqual(text.count('"%~dp0bench" %*'), 2)
        for line in text.splitlines():
            if line.startswith("echo "):
                self.assertNotRegex(line.removesuffix(" 1>&2"), r"[%()&|<>]")

    @unittest.skipUnless(os.name == "nt", "cmd.exe is Windows' own")
    def test_it_runs(self):
        ran = subprocess.run(["cmd", "/c", str(REPO / "bench.cmd"), "setup", "--help"], capture_output=True)
        self.assertEqual(ran.returncode, 0, ran.stderr)


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main())
