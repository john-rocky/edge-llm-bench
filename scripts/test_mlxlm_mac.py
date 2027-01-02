#!/usr/bin/env python3
"""Contract checks of the mlx-lm arm, MLX in two versions in one session: scripts/mlxlm_mac.py, its
bench_matrix_mac.sh dispatch, validate_cells.py rows, dashboard_job capture names and session_check's pin.
Stand-in mlx / mlx_lm packages in two stand-in venvs; no GPU, no model, no network (runs on Linux).

  python3 scripts/test_mlxlm_mac.py
"""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
import answer_check  # noqa: E402
import mac_footprint  # noqa: E402
import measured_files  # noqa: E402
import mlxlm_mac  # noqa: E402
import public_files  # noqa: E402
import validate_cells  # noqa: E402
import which_unit  # noqa: E402

unittest.mock.patch.object(public_files, "not_public", return_value="").start()      # the made-up records name files that no table has

REV = "a" * 40
MODEL = "mlx-community/test-model-4bit"
CACHED = f"{MODEL}/{REV}"
LIBS = ("mlx/core.cpython-314-darwin.so", "mlx/lib/libmlx.dylib", "mlx/lib/mlx.metallib")

RUSAGE_STUB = """
import atexit
import ctypes
import errno
import os
import sys
import time
from types import SimpleNamespace

atexit.register(lambda: print("sampler exited", file=sys.stderr))
calls = 0

def pid_rusage(pid):
    global calls
    assert pid == os.getppid() and "mlx.core" not in sys.modules
    calls += 1
    mode = os.getenv("STUB_READ")
    if mode == "slow":
        time.sleep(0.4)
    if mode == "die" and calls == 2:
        os._exit(1)
    if mode == "denied":
        ctypes.set_errno(errno.EACCES)
        return None
    return SimpleNamespace(ri_phys_footprint=0 if mode == "zero" else (1000 + calls) << 20,
                           ri_lifetime_max_phys_footprint=(3000 + calls) << 20)
"""


CORE_STUB = '''
import os
if "STUB_EXPECT_SDPA" in os.environ:
    assert os.environ.get("MLX_SDPA_D512_MIN_KL") == os.environ["STUB_EXPECT_SDPA"]
_peak = [0]
def _allocate(n):  # the stand-in engine allocates while it generates
    _peak[0] += n
def reset_peak_memory():
    _peak[0] = 0
def get_peak_memory():
    return _peak[0]
'''

LM_STUB = '''
import __main__
import os
import random
import time
from types import SimpleNamespace

class Clock:
    now = 0.0
    def perf_counter(self):
        return self.now
    def sleep(self, seconds):
        self.now += seconds

# Only the runner in this subprocess shares the package's clock.
clock = Clock()
if os.getenv("STUB_READ") != "slow":  # The slow sampler test measures real time outside the reads.
    __main__.time = clock
SPEED = float(open(os.path.join(os.path.dirname(__file__), "speed.txt")).read())
WORDS = ("on-device AI keeps private data on the phone so replies work offline without any cloud "
         "round trip and a local model answers quickly even in airplane mode while battery use stays "
         "modest because the accelerator handles dense math").split()

class Tokenizer:
    chat_template = "stand-in"
    def __init__(self):
        self._eos_token_ids = {2}
    @property
    def eos_token_ids(self):
        return self._eos_token_ids
    def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True):
        assert not tokenize and add_generation_prompt
        return "<bos><user>" + messages[0]["content"] + "<model>"
    def encode(self, text, add_special_tokens=True):
        clock.sleep(float(os.environ.get("STUB_TOKENS_S", 0)))
        return [1] + [3 + i % 50 for i in range(len(text) // 4)]
    def decode(self, toks):
        mixed = random.Random(0)        # a reply that goes round in circles counts in no order
        return " ".join(mixed.choice(WORDS) for t in toks)

def load(path):
    assert os.environ.get("HF_HUB_OFFLINE") == "1"
    return object(), Tokenizer()

def stream_generate(model, tokenizer, prompt, max_tokens, prefill_step_size):
    n = 0
    if os.getenv("STUB_READ") != "slow":  # keep file I/O out of the pass timed against the slow reader
        calls = os.path.join(os.path.dirname(__file__), "calls.txt")
        with open(calls, "a") as fh:
            fh.write("call\\n")
        n = sum(1 for _ in open(calls))
        if str(n) == os.environ.get("STUB_HANG_AT"):
            time.sleep(600)
        if os.environ.get("STUB_FAIL_AT") and n == int(os.environ["STUB_FAIL_AT"]):
            raise RuntimeError("stand-in engine error" + os.environ.get("STUB_ERROR", ""))
    import mlx.core
    mlx.core._allocate(1500000000)
    count = len(prompt)
    prompt_s = float(os.environ.get("STUB_PROMPT_S", 0)) or count / (1000.0 * SPEED)
    reply_s = float(os.environ.get("STUB_REPLY_S", 0)) or max_tokens / (100.0 * SPEED)
    if os.getenv("STUB_READ") == "periodic":
        time.sleep(prompt_s)  # The separate sampler needs real time between its readings.
    clock.sleep(prompt_s)
    if str(n) == os.environ.get("STUB_SLOW_AT"):
        reply_s *= 2
    for i in range(max_tokens):
        clock.sleep(reply_s / max_tokens)
        tok = 2 if i == 10 else 3 + (i * 7) % 200
        if tok in tokenizer.eos_token_ids:
            return
        text = "" if i < int(os.environ.get("STUB_HELD_BACK", 0)) else " word"      # a tokenizer may hold a text back until it can be read
        yield SimpleNamespace(token=tok, text=text, prompt_tokens=count, prompt_tps=count / prompt_s,
                              generation_tokens=i + 1, generation_tps=max_tokens / reply_s)
'''


VLM_HELPER = "mlx-community/test-helper"
VLM_REV = "b" * 40
VLM_TASK = "short-chat-code-gen256"
VLM_STUB = r'''
import json
import os
from pathlib import Path
from types import SimpleNamespace


def note(*entry):
    with open(os.environ["VLM_CALLS"], "a") as out:
        out.write(json.dumps(entry) + "\n")


class Tokenizer:
    eos_token_ids = [2]

    def apply_chat_template(self, messages, *, tokenize, add_generation_prompt, enable_thinking):
        assert len(messages) == 1 and messages[0]["role"] == "user"
        assert not tokenize and add_generation_prompt and not enable_thinking
        note("template", messages[0]["content"])
        return "user: " + messages[0]["content"] + "\nassistant:"


def load(path):
    note("load", path)
    tokenizer = Tokenizer()
    processor = tokenizer if os.environ.get("VLM_TOKENIZER_ONLY") else SimpleNamespace(tokenizer=tokenizer)
    return SimpleNamespace(path=path), processor


def stream_generate(model, processor, prompt, *, max_tokens, temperature, **kwargs):
    assert Path(model.path, "config.json").is_file()
    assert getattr(processor, "tokenizer", processor).eos_token_ids == [2]
    assert isinstance(prompt, str) and prompt.startswith("user: ") and prompt.endswith("assistant:")
    assert max_tokens == 256 and temperature == 0.0
    note("generate", sorted(kwargs))
    if kwargs:
        helper = kwargs["draft_model"]
        assert helper.checked
        if os.environ.get("VLM_DSPARK"):
            assert set(kwargs) == {"draft_model", "draft_kind"} and kwargs["draft_kind"] == "dflash"
            # dflash records the actual block minus its anchor, even for a shorter last round.
            for block, accepted in ((helper.config.block_size, 4), (3, 1)):
                helper.rounds += 1
                helper.took += accepted
                helper.guessed += block - 1
        else:
            assert set(kwargs) == {"draft_model", "draft_kind", "draft_block_size"} and kwargs["draft_kind"] == "mtp" and kwargs["draft_block_size"] == 4
            if not os.environ.get("VLM_NO_ROUND"):
                helper.rounds, helper.took, helper.guessed = helper.rounds + 2, helper.took + 3.0, helper.guessed + 6
    for part, count, reason in (("A Library class ", 4, None),
                                ("can lend every book to one member and record its due date.", 23, None),
                                ("", 24, "stop")):
        yield SimpleNamespace(text=part, prompt_tokens=42, generation_tokens=count, prompt_tps=100,
                              generation_tps=70 if kwargs else 50, peak_memory=1.5, finish_reason=reason)
'''

VLM_COMMON_STUB = '''
def speculative_stats_snapshot(helper):
    return helper.rounds, helper.took, helper.guessed


def speculative_stats_since(helper, before):
    if helper.rounds == before[0]:
        return None, None, None
    return helper.rounds - before[0], int(round(helper.took - before[1])), helper.guessed - before[2]
'''

VLM_DRAFTER_STUB = '''
import os
from pathlib import Path
from types import SimpleNamespace
from mlx_vlm import note


def load_drafter(path):
    assert Path(path, "model.safetensors").is_file()
    note("load helper", path)
    draft = SimpleNamespace(checked=False, rounds=5, took=7.0, guessed=15)      # as after an earlier reply
    if os.environ.get("VLM_DSPARK"):
        draft.config = SimpleNamespace(block_size=8)
        return draft, "dflash"
    return draft, "mtp"


def validate_drafter_compatibility(model, drafter, kind):
    assert model.path and kind == ("dflash" if os.environ.get("VLM_DSPARK") else "mtp")
    note("validate helper")
    if os.environ.get("VLM_BAD_HELPER"):
        raise ValueError("helper width differs")
    drafter.checked = True
'''


def fake_venv(root, name, mlx, metal, lm, speed):
    """A venv stand-in: bin/python runs this interpreter with a site folder holding stand-in mlx and
    mlx_lm packages, their dist-info versions and engine library files -> (venv, {library: sha256})."""
    venv = root / name
    site = venv / "site"
    (site / "mlx" / "lib").mkdir(parents=True)
    (site / "mlx" / "core.py").write_text(CORE_STUB)
    (site / "mlx_lm").mkdir()
    (site / "mlx_lm" / "__init__.py").write_text(LM_STUB)
    (site / "mlx_lm" / "speed.txt").write_text(str(speed))
    libs = {}
    for rel in LIBS:
        (site / rel).write_bytes(f"{rel} {name}".encode())
        libs[rel] = hashlib.sha256((site / rel).read_bytes()).hexdigest()
    for dist, version in (("mlx", mlx), ("mlx_metal", metal), ("mlx_lm", lm), ("transformers", "5.24.1")):
        info = site / f"{dist}-{version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {dist.replace('_', '-')}\nVersion: {version}\n")
    (venv / "bin").mkdir()
    py = venv / "bin" / "python"
    py.write_text(f'#!/bin/sh\nPYTHONPATH="${{SHADOW_PATH:+$SHADOW_PATH:}}{site}${{PYTHONPATH:+:$PYTHONPATH}}" exec "{sys.executable}" "$@"\n')
    py.chmod(0o755)
    return venv, libs


def entry(venv, version, libs, lm="0.32.2"):
    return {"engine_version": version, "venv": str(venv), "python": "3.14.6",
            "packages": {"mlx": version, "mlx-metal": version, "mlx-lm": lm, "transformers": "5.24.1"},
            "engine_libraries": {rel: {"sha256": sha} for rel, sha in libs.items()}}


def stage_repo(root, pinned, beside):
    """A copy of the parts of the repo the runner reads, with stand-in registry entries."""
    repo = root / "repo"
    shutil.copytree(REPO / "scripts", repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(REPO / "prompts" / "text", repo / "prompts" / "text")
    shutil.copytree(REPO / "schema", repo / "schema")
    (repo / "android" / "bench").mkdir(parents=True)
    shutil.copy(REPO / "android" / "bench" / "parsers.py", repo / "android" / "bench" / "parsers.py")
    (repo / "ops" / "dashboard-v1").mkdir(parents=True)
    shutil.copy(REPO / "ops" / "dashboard-v1" / "schedule.json", repo / "ops" / "dashboard-v1" / "schedule.json")
    lock = json.loads((REPO / "environment.lock.json").read_text())
    lock["arms"]["mlx-lm"]["mac"] = pinned
    (repo / "environment.lock.json").write_text(json.dumps(lock))
    pins = json.loads((REPO / "ops" / "beside-pins.json").read_text())
    pins["mlx-lm"] = {beside["engine_version"]: beside}
    (repo / "ops" / "beside-pins.json").write_text(json.dumps(pins))
    return repo


def hf_snapshot(root):
    folder = root / "hub" / ("models--" + MODEL.replace("/", "--")) / "snapshots" / REV
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"model_type": "test", "quantization": {"group_size": 64, "bits": 4}}))
    (folder / "model.safetensors").write_bytes(b"weights")
    (folder / "tokenizer.json").write_text("{}")
    return folder


class Thinking(unittest.TestCase):
    def test_the_template_hears_what_the_app_says(self):
        """mlx-lm 0.32.2, tokenizer_utils.py: its wrapper passes enable_thinking=has_thinking when the caller passes nothing"""
        said = []

        class Inner:
            chat_template = "stand-in"

            def apply_chat_template(self, messages, **options):
                said.append(options.get("enable_thinking"))
                return messages[0]["content"]

        class Wrapper:
            chat_template, _chat_template, _tokenizer = "stand-in", None, Inner()

            def apply_chat_template(self, messages, **options):
                return self._tokenizer.apply_chat_template(messages, **{"enable_thinking": True, **options})

            def encode(self, text, add_special_tokens=True):
                return [1] * len(text)

        for model, told in (("mlx-community/gemma-4-e4b-it-4bit", None), ("mlx-community/Qwen3-4B-4bit", None),
                            ("mlx-community/Qwen3.5-4B-MLX-4bit", False), ("ornith-ai/Ornith-1.5-9B-MLX-4bit", False),
                            ("mlx-community/MiniCPM5-2B-8bit", True)):
            mlxlm_mac.prepare_prompt(Wrapper(), "question", thinking=mlxlm_mac.told_to_think(model))
            self.assertIs(said.pop(), told, model)


class Registry(unittest.TestCase):
    def test_repo_registry(self):
        """The committed entries: the pin 0.32.5 in the lock, 0.33.0 beside it, both with mlx-lm 0.32.2."""
        pinned, pin_version = mlxlm_mac.load_entry(REPO / "environment.lock.json", REPO / "ops" / "beside-pins.json", "")
        self.assertEqual((pin_version, pinned["packages"]["mlx"], pinned["packages"]["mlx-lm"]), ("0.32.5", "0.32.5", "0.32.2"))
        beside, _ = mlxlm_mac.load_entry(REPO / "environment.lock.json", REPO / "ops" / "beside-pins.json", "0.33.0")
        self.assertEqual((beside["engine_version"], beside["packages"]["mlx-metal"], beside["packages"]["mlx-lm"]),
                         ("0.33.0", "0.33.0", "0.32.2"))
        for e in (pinned, beside):
            self.assertEqual(sorted(e["engine_libraries"]), sorted(LIBS))
            for spec in e["engine_libraries"].values():
                self.assertRegex(spec["sha256"], r"^[0-9a-f]{64}$")
        with self.assertRaises(mlxlm_mac.NotStaged):
            mlxlm_mac.load_entry(REPO / "environment.lock.json", REPO / "ops" / "beside-pins.json", "0.32.5")
        with self.assertRaises(mlxlm_mac.NotStaged):
            mlxlm_mac.load_entry(REPO / "environment.lock.json", REPO / "ops" / "beside-pins.json", "9.9.9")
        self.assertEqual(validate_cells.mlxlm_versions(), ("0.32.5", {"0.33.0"}))

    def test_a_helper_whose_content_nobody_can_tell_does_not_start(self):
        args = unittest.mock.Mock(model_id="org/model", drafter_file="org/helper")
        entry = {"where": "beside", "revision": "b" * 40, "sha256": "a" * 64}
        with unittest.mock.patch.object(mlxlm_mac.drafters, "load_table", return_value={"mlx-vlm": {"org/model": {"org/helper": entry}}}), \
                unittest.mock.patch.object(mlxlm_mac, "model_folder", return_value=(Path("/folder"), [])):
            for key in (None, "c" * 64):
                with unittest.mock.patch.object(measured_files, "folder_key", return_value=key), self.assertRaises(mlxlm_mac.NotStaged):
                    mlxlm_mac.helper_folder(args)
            with unittest.mock.patch.object(measured_files, "folder_key", return_value="a" * 64):
                self.assertEqual(mlxlm_mac.helper_folder(args)[1], {"where": "beside", "repo": "org/helper", "revision": "b" * 40, "sha256": "a" * 64})

    def test_a_helper_from_our_own_download_is_read(self):
        """No name in the cache tells its sha256 then, and most helpers are bigger than the files that folder_key reads otherwise."""
        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.dict(os.environ, HF_HUB_CACHE=tmp):
            folder = Path(tmp) / "models--org--helper/snapshots" / ("b" * 40)
            folder.mkdir(parents=True)
            (folder / "config.json").write_text("{}")
            weights = folder / "model.safetensors"
            weights.touch()
            os.truncate(weights, measured_files.SMALL + 1)
            entry = {"where": "beside", "revision": "b" * 40, "sha256": answer_check.content_key(folder)}
            args = unittest.mock.Mock(model_id="org/model", drafter_file="org/helper")
            with unittest.mock.patch.object(mlxlm_mac.drafters, "load_table", return_value={"mlx-vlm": {"org/model": {"org/helper": entry}}}):
                self.assertEqual(mlxlm_mac.helper_folder(args)[1]["sha256"], entry["sha256"])
                os.truncate(weights, measured_files.SMALL + 2)
                with self.assertRaises(mlxlm_mac.NotStaged):
                    mlxlm_mac.helper_folder(args)

    def test_quantization_label(self):
        self.assertEqual(mlxlm_mac.quantization_label({"quantization": {"group_size": 64, "bits": 4}}), "mlx-affine-4bit-g64")
        self.assertEqual(mlxlm_mac.quantization_label({"quantization": {"group_size": 32, "bits": 8, "mode": "affine",
                                                                         "lm_head": {"bits": 6}}}),
                         "mlx-affine-8bit-g32-+1-layer-overrides")
        self.assertTrue(mlxlm_mac.quantization_label({"torch_dtype": "bfloat16"}).startswith("mlx-unquantized"))


class Cells(unittest.TestCase):
    def check(self, *lines):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.cells"
            path.write_text("\n".join(lines) + "\n")
            errors, _ = validate_cells.validate_file(str(path))
            rows = validate_cells.measured_mac_rows(str(path))
        return errors, rows

    def test_rows(self):
        base = f"mac mlx-lm {MODEL} long-context-1024-gen256 revision={REV} runs=3"
        errors, rows = self.check(base, base + " beside=0.33.0", f"mac mlx-lm {MODEL} short-chat file=/x/y runs=3")
        self.assertEqual(errors, [])
        self.assertEqual(len(rows), 3, "the beside row is a measured Mac row like the ExecuTorch one")
        for line, want in ((base + " beside=0.33.1", "not an mlx-lm release"),
                           (base + " beside=0.32.5", "is the pinned mlx-lm release"),
                           (f"mac mlx-lm {MODEL} long-context-1024-gen256 runs=3", "exactly one of file="),
                           (f"mac mlx-lm {MODEL} long-context-1024-gen256 revision=abc", "40-hex"),
                           (f"mac mlx-lm {MODEL} long-context-1024-gen256 file=rel/dir", "local folder path"),
                           (f"mac mlx-lm {MODEL} long-context-1024-gen256 file=/x revision={REV}", "exactly one of"),
                           (base + " context-tokens=2048", "takes no context-tokens="),
                           (f"mac mlx-lm {MODEL} long-context-2048-gen256-noref revision={REV}", "v1 tasks"),
                           (f"android mlx-lm {MODEL} short-chat revision={REV}", "Mac-only")):
            errors, _ = self.check(line)
            self.assertTrue(any(want in e for e in errors), (line, errors))
        for size in (3072, 4096, 7168, 8192, 15360, 16384, 31744, 32768):
            task = f"long-context-{size}-gen256"
            self.assertIn(task, mlxlm_mac.TASKS)
            errors, _ = self.check(f"mac mlx-lm {MODEL} {task} revision={REV}")
            self.assertEqual(errors, [], task)
        _, rows = self.check(f"mac llama.cpp {MODEL} short-chat beside=b13368")
        self.assertEqual(len(rows), 0, "other Mac runtimes' beside rows stay dropped")


class Footprint(unittest.TestCase):
    def test_a_partial_reply_has_the_same_deadline(self):
        sampler = mac_footprint.FootprintSampler()
        sampler.error = None
        sampler.child = unittest.mock.Mock(stdout=io.BytesIO(b"{"))
        with unittest.mock.patch("select.select", side_effect=[([1], [], []), ([], [], [])]) as ready, \
                unittest.mock.patch("time.monotonic", side_effect=[1, 1, 4]):
            self.assertEqual(sampler.exchange(b"+"), {})
        self.assertEqual(sampler.error, "footprint sampler timed out")
        self.assertEqual([call.args[-1] for call in ready.call_args_list], [5, 2])
        sampler.child.kill.assert_called_once()
        sampler.child.wait.assert_called_once()

    def test_an_open_pipe_does_not_keep_an_orphan_reading(self):
        with unittest.mock.patch("os.getppid", return_value=2), unittest.mock.patch("os.read", return_value=b"") as read:
            mac_footprint.sample(1)
            read.assert_not_called()

    def test_the_first_and_last_readings_count_only_towards_the_peak(self):
        self.assertIn("at least three", mlxlm_mac.FOOTPRINT_BASIS)
        for readings, middle in (((90, 10, 20, 80), 15), ((90, 10), 50)):
            usage = unittest.mock.Mock()
            usage.pid_rusage.side_effect = [unittest.mock.Mock(ri_phys_footprint=n << 20, ri_lifetime_max_phys_footprint=100 << 20)
                                           for n in readings]
            ready = [([0], [], [])] + [([], [], [])] * (len(readings) - 2) + [([0], [], [])] * 2
            with unittest.mock.patch.dict(sys.modules, mac_rusage=usage), unittest.mock.patch("os.read", side_effect=[b"+", b"-", b""]), \
                    unittest.mock.patch("select.select", side_effect=ready), unittest.mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                mac_footprint.sample(os.getppid())
            reply = json.loads(out.getvalue().splitlines()[-1])
            self.assertEqual((reply["memoryMedianMB"], reply["memoryPeakDuringDecodeMB"]), (middle, 90))


class Runner(unittest.TestCase):
    """The instrument and the Mac runner end to end, in a staged copy of the repo."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.venv_a, libs_a = fake_venv(root, "mlx0325", "0.32.5", "0.32.5", "0.32.2", 1.0)
        cls.venv_b, libs_b = fake_venv(root, "mlx0330", "0.33.0", "0.33.0", "0.32.2", 1.1)
        cls.pinned, cls.beside = entry(cls.venv_a, "0.32.5", libs_a), entry(cls.venv_b, "0.33.0", libs_b)
        cls.repo = stage_repo(root, cls.pinned, cls.beside)
        (cls.repo / "scripts/mac_rusage.py").write_text(RUSAGE_STUB)
        cls.folder = hf_snapshot(root)
        package = cls.venv_b / "site" / "mlx_vlm"
        (package / "speculative" / "drafters").mkdir(parents=True)
        (package / "__init__.py").write_text(VLM_STUB)
        (package / "speculative" / "common.py").write_text(VLM_COMMON_STUB)
        (package / "speculative" / "drafters" / "__init__.py").write_text(VLM_DRAFTER_STUB)
        cls.vlm_metadata = package.parent / "mlx_vlm-0.8.6.dist-info" / "METADATA"
        cls.vlm_metadata.parent.mkdir()
        cls.vlm_metadata.write_text("Metadata-Version: 2.1\nName: mlx-vlm\nVersion: 0.8.6\n")
        lock_path = cls.repo / "environment.lock.json"
        lock = json.loads(lock_path.read_text())
        lock["arms"]["mlx-vlm"]["mac"] = {**cls.beside, "engine_version": "0.8.6",
                                          "packages": {**cls.beside["packages"], "mlx-vlm": "0.8.6"}}
        lock_path.write_text(json.dumps(lock))
        registry = cls.repo / "models" / "drafters.json"
        registry.parent.mkdir()
        registry.write_text(json.dumps({"mlx-vlm": {MODEL: {VLM_HELPER: {"where": "beside", "revision": VLM_REV, "blockSize": 4}}}}))
        cls.helper = root / "hub" / ("models--" + VLM_HELPER.replace("/", "--")) / "snapshots" / VLM_REV
        shutil.copytree(cls.folder, cls.helper, ignore=shutil.ignore_patterns("tokenizer.json"))
        # The runner refuses to start beside a heavy export: a stand-in ps keeps this host's own jobs out of the test.
        ps = root / "bin" / "ps"
        ps.parent.mkdir()
        ps.write_text('#!/bin/sh\ncase "$1" in -Awwo) echo "S init" ;; *) echo "0.0 1 0 init" ;; esac\n')
        ps.chmod(0o755)
        cls.env = dict(os.environ, HF_HUB_CACHE=str(root / "hub"), BASE_COOLDOWN="0", GATE_RETRY="0",
                       GUARD_WAIT="0", PATH=f"{ps.parent}:{os.environ['PATH']}")
        for key in [k for k in cls.env if k.startswith(("MLXLM_PYTHON", "MLXVLM_PYTHON")) or k in ("BENCH_EXTRA_PINS", "BENCH_WEEK_MAC_DRAFTER_TABLE")]:
            del cls.env[key]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def instrument(self, python, *args, **env):
        return subprocess.run([str(python), str(self.repo / "scripts" / "mlxlm_mac.py"), *args],
                              capture_output=True, text=True, env=dict(self.env, **env))

    def calls(self, venv):
        path = venv / "site" / "mlx_lm" / "calls.txt"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def vlm(self, name, **env):
        out = Path(self.tmp.name) / f"{name}.jsonl"
        calls = out.with_suffix(".calls")
        run = self.instrument(self.venv_b / "bin/python", "--package", "mlx-vlm", "--model-id", MODEL,
                              "--revision", REV, "--task", VLM_TASK, "--runs", "1", "--output", str(out),
                              "--drafter", "on", "--drafter-file", VLM_HELPER, VLM_CALLS=str(calls), **env)
        return run, out, calls

    def test_sampler_exits_when_the_parent_is_killed(self):
        # The child inherits stderr. Its exit closes the last writer, even while sampling.
        code = """from mac_footprint import FootprintSampler
import time
with FootprintSampler() as sampler:
    sampler.begin()
    assert not sampler.error, sampler.error
    print('ready', flush=True)
    time.sleep(20)
"""
        for stop in ("kill", "terminate"):
            with subprocess.Popen([sys.executable, "-c", code], cwd=self.repo / "scripts",
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as parent:
                self.assertEqual(parent.stdout.readline(), "ready\n")
                getattr(parent, stop)()
                _, err = parent.communicate(timeout=5)
                self.assertIn("sampler exited", err)

    def test_pass_sampling_and_clocks(self):
        import build_summary
        import render_leaderboard as board
        root = Path(self.tmp.name) / "memory"
        out = root / "raw/2026-12-21-test-mac/runs.jsonl"
        run = self.instrument(self.venv_a / "bin/python", "--model-id", MODEL, "--revision", REV, "--task",
                              "short-chat", "--runs", "1", "--output", str(out), STUB_READ="slow")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stderr.count("sampler exited"), 1)
        first, later = [json.loads(line) for line in out.read_text().splitlines()]
        reads = 0
        for rec in (first, later):
            m, c = rec["metrics"], rec["conditions"]
            self.assertLess(c["launchWallSeconds"], 0.3)
            self.assertLess(m["firstTokenLatencyMS"], 300)
            self.assertIn("phys_footprint", c["memoryBasis"])
            self.assertIn("mx.get_peak_memory", c["memoryBasis"])
            n = m["memorySampleCount"]
            self.assertGreaterEqual(n, 2)
            self.assertEqual(m["memoryMedianMB"], 1000 + reads + (n + 1) / 2)
            reads += n
            self.assertEqual(m["memoryPeakDuringDecodeMB"], 1000 + reads)
            self.assertEqual(m["memoryLifetimePeakMB"], 3000 + reads)
            self.assertEqual(m["memoryPeakAllocatedMB"], 1500)
            rec["device"]["modelIdentifier"] = "Mac16,9"
        out.write_text("".join(json.dumps(r) + "\n" for r in (first, later)))
        summary, _ = build_summary.build_device([str(root / "raw")], str(root / "summary"))
        with open(summary, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        a = board.arm_row(rows)
        self.assertEqual((a["mem"], a["mem_peak"], a["mem_peak_since_start"]),
                         (m["memoryMedianMB"], m["memoryPeakDuringDecodeMB"], m["memoryLifetimePeakMB"]))
        old = dict(later, metrics={k: v for k, v in m.items() if not k.startswith("memory") or k == "memoryPeakAllocatedMB"})
        row = build_summary.device_row(str(out), old, {})
        self.assertFalse(any(row[k] for k in ("mem_footprint_peak_mb", "mem_footprint_median_mb", "mem_peak_since_start_mb")))

    def test_missing_footprint_does_not_cost_a_pass(self):
        for fault, why in (("die", "exited"), ("denied", "Permission denied"), ("zero", "empty")):
            out = Path(self.tmp.name) / f"{fault}.jsonl"
            run = self.instrument(self.venv_a / "bin/python", "--model-id", MODEL, "--revision", REV, "--task",
                                  "short-chat", "--runs", "1", "--output", str(out), STUB_READ=fault)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            recs = [json.loads(line) for line in out.read_text().splitlines()]
            self.assertEqual([r["status"] for r in recs], ["ok", "ok"])
            for rec in recs:
                self.assertIn(why, rec["conditions"]["memoryBasis"])
                self.assertEqual({k: v for k, v in rec["metrics"].items() if k.startswith("memory")},
                                 {"memoryPeakAllocatedMB": 1500})

    def test_vlm_pair_runs_through_the_mac_matrix_and_keeps_model_stops(self):
        import dashboard_job
        from render_dashboard import load_cells

        root = Path(self.tmp.name)
        cells, calls = root / "vlm.cells", root / "vlm.calls"
        cells.write_text("".join(f"mac mlx-vlm {MODEL} {VLM_TASK} revision={REV} runs=2 drafter={mode} drafter-file={VLM_HELPER}\n"
                                 for mode in ("off", "on")))
        cmd = ["bash", str(self.repo / "scripts/bench_matrix_mac.sh"), "run", str(cells)]
        env = dict(self.env, CAMPAIGN="vlm", VLM_CALLS=str(calls), HOME=str(root))
        # The helper has no tokenizer. Both halves check its folder before the cooldown.
        self.helper.rename(self.helper.with_name("unstaged"))
        try:
            dry = subprocess.run([*cmd, "--dry-run"], capture_output=True, text=True, env=env)
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertEqual(dry.stdout.count("reason=mlx-vlm-not-staged"), 2, dry.stdout)
            self.assertFalse(calls.exists())
        finally:
            self.helper.with_name("unstaged").rename(self.helper)
        run = subprocess.run(cmd, capture_output=True, text=True, env=env)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("yardstick: not needed", run.stdout)
        self.assertTrue(calls.exists(), run.stdout + run.stderr)
        opened = [json.loads(line) for line in calls.read_text().splitlines()]
        self.assertEqual([x for x in opened if x[0] == "load"], [["load", str(self.folder)]] * 2)
        self.assertEqual([x for x in opened if "helper" in x[0]], [["load helper", str(self.helper)], ["validate helper"]])
        self.assertEqual([x[1] for x in opened if x[0] == "generate"], [[]] * 3 + [["draft_block_size", "draft_kind", "draft_model"]] * 3)
        question = (REPO / "prompts/text" / (VLM_TASK + ".txt")).read_text(encoding="utf-8")
        self.assertEqual([x[1] for x in opened if x[0] == "template"], [question] * 6)
        cam = self.repo / "results/raw/vlm"
        self.addCleanup(shutil.rmtree, cam)
        self.assertEqual(sorted(p.name for p in cam.glob("*.jsonl")), sorted(map(dashboard_job.mac_capture_name, load_cells(str(cells)))))
        for mode, counts in (("off", (0, 0, 0, 0)), ("on", (6, 3, 50.0, 2.5))):
            path, = cam.glob(f"*_drafter-{mode}_*.jsonl")
            self.assertNotIn(str(root), path.read_text())
            recs = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual([r["conditions"]["runIndex"] for r in recs], [0, 1, 2])
            self.assertEqual([r["metrics"]["coldRun"] for r in recs], [True, False, False])
            for rec in recs:
                self.assertEqual((rec["runtime"], rec["engineVersion"], rec["status"]), (f"mlx-vlm-drafter-{mode}", "0.8.6", "ok"))
                self.assertEqual(rec["decodedText"], "A Library class can lend every book to one member and record its due date.")
                self.assertEqual(rec["model"]["file"], CACHED)
                self.assertEqual((rec["model"]["sha256"], rec["provenance"]["modelShaSource"]), (measured_files.folder_key(self.folder), "host"))
                cond, met = rec["conditions"], rec["metrics"]
                self.assertIn("mlx_vlm.stream_generate", cond["memoryBasis"])
                self.assertIn("phys_footprint", cond["memoryBasis"])
                self.assertGreater(met["memoryPeakDuringDecodeMB"], 1000)
                self.assertIs(cond["speculativeDecoding"], mode == "on")
                self.assertIs(cond["stopTokensIgnored"], False)
                self.assertEqual(cond["engines"]["mlx"], "0.33.0")
                self.assertEqual(cond["drafter"], dict(zip(("guessedTokens", "acceptedTokens", "acceptedPct", "tokensPerRound"), counts),
                                                     where="beside", repo=VLM_HELPER, revision=VLM_REV, sha256=measured_files.folder_key(self.helper), blockSize=4))
                self.assertEqual((met["stopReason"], met["generatedTokenCount"], met["promptTokenCount"]), ("stop", 24, 42))
                self.assertEqual((met["memoryPeakAllocatedMB"], met["decodeTokensPerSecond"], met["promptTokensPerSecond"]),
                                 (1500, 70 if mode == "on" else 50, 100))

    def test_vlm_dspark_uses_config_and_counts_each_reply(self):
        table = Path(self.tmp.name) / "dspark.json"
        table.write_text(json.dumps({"mlx-vlm": {MODEL: {VLM_HELPER: {"where": "beside", "revision": VLM_REV}}}}))
        run, out, _ = self.vlm("dspark", VLM_DSPARK="1", BENCH_WEEK_MAC_DRAFTER_TABLE=str(table))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        rows = list(map(json.loads, out.read_text().splitlines()))
        self.assertEqual(len(rows), 2)
        for rec in rows:
            cond = rec["conditions"]
            self.assertEqual(cond["engineSettings"]["draft_kind"], "dflash")
            self.assertNotIn("draft_block_size", cond["engineSettings"])
            self.assertEqual(cond["drafter"], dict(where="beside", repo=VLM_HELPER, revision=VLM_REV, sha256=measured_files.folder_key(self.helper), guessedTokens=9,
                                                   acceptedTokens=5, acceptedPct=55.6, tokensPerRound=3.5))

    def test_vlm_refuses_a_helper_that_was_changed(self):
        table = Path(self.tmp.name) / "other.json"
        table.write_text(json.dumps({"mlx-vlm": {MODEL: {VLM_HELPER: {"where": "beside", "revision": VLM_REV, "sha256": "c" * 64}}}}))
        run, out, _ = self.vlm("changed", BENCH_WEEK_MAC_DRAFTER_TABLE=str(table))
        self.assertEqual(run.returncode, mlxlm_mac.EXIT_NOT_STAGED, run.stdout + run.stderr)
        self.assertIn(f"is not {VLM_HELPER} at {VLM_REV}", run.stderr)
        self.assertFalse(out.exists())

    def test_vlm_marks_a_reply_without_one_guess(self):
        import run_flags

        run, out, _ = self.vlm("rounds", VLM_NO_ROUND="1", VLM_TOKENIZER_ONLY="1")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        for rec in map(json.loads, out.read_text().splitlines()):
            stats = rec["conditions"]["drafter"]
            self.assertEqual([stats[k] for k in ("guessedTokens", "acceptedTokens", "acceptedPct", "tokensPerRound")], [0] * 4)
            self.assertIn("drafter-did-not-run", run_flags.flags_of(rec))

    def test_vlm_question_without_budget(self):
        task = "long-context-unlisted"
        (self.repo / "prompts/text" / (task + ".txt")).write_text("A question")
        run = self.instrument(self.venv_b / "bin/python", "--package", "mlx-vlm", "--model-id", MODEL,
                              "--revision", REV, "--task", task, "--dry-run", "--output", str(self.repo / "no.jsonl"),
                              "--drafter", "off", "--drafter-file", VLM_HELPER)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn("budget", run.stderr)

    def test_vlm_refuses_an_incompatible_helper_before_generation(self):
        run, out, calls = self.vlm("bad-helper", VLM_BAD_HELPER="1")
        self.assertEqual(run.returncode, 75, run.stdout + run.stderr)
        self.assertIn("helper width differs", run.stderr)
        self.assertEqual([json.loads(line)[0] for line in calls.read_text().splitlines()], ["load", "load helper", "validate helper"])
        self.assertFalse(out.exists())

    def test_vlm_refuses_another_package_version_before_loading(self):
        good = self.vlm_metadata.read_text()
        self.vlm_metadata.write_text(good.replace("0.8.6", "0.8.5"))
        try:
            run, out, calls = self.vlm("wrong-version")
        finally:
            self.vlm_metadata.write_text(good)
        self.assertEqual(run.returncode, 75, run.stdout + run.stderr)
        self.assertIn("mlx-vlm 0.8.5 (registered 0.8.6)", run.stderr)
        self.assertFalse(out.exists() or calls.exists())

    def test_registry_and_import_refusals(self):
        """An entry that does not hash every library, or whose versions are not its engine_version, or code
        imported from outside the checked distribution: nothing runs."""
        root = Path(self.tmp.name)
        out = root / "refuse2.jsonl"
        py = self.venv_a / "bin" / "python"
        common = ["--model-id", MODEL, "--revision", REV, "--task", "short-chat", "--runs", "1", "--output", str(out)]
        lock = json.loads((self.repo / "environment.lock.json").read_text())
        partial = json.loads(json.dumps(self.pinned))
        del partial["engine_libraries"]["mlx/core.cpython-314-darwin.so"]
        lock["arms"]["mlx-lm"]["mac"] = partial
        (root / "partial.lock.json").write_text(json.dumps(lock))
        r = self.instrument(py, *common, "--lock", str(root / "partial.lock.json"))
        self.assertEqual(r.returncode, 75)
        self.assertIn("does not hash mlx/core.cpython-314-darwin.so", r.stderr)
        # a beside label 0.33.0 whose packages are the pinned 0.32.5 ones
        pins = {"mlx-lm": {"0.33.0": dict(json.loads(json.dumps(self.pinned)), engine_version="0.33.0")}}
        (root / "mislabel.pins.json").write_text(json.dumps(pins))
        r = self.instrument(py, *common, "--beside", "0.33.0", "--beside-pins", str(root / "mislabel.pins.json"))
        self.assertEqual(r.returncode, 75)
        self.assertIn("are not its engine_version", r.stderr)
        # another mlx_lm earlier on the path than the installed one
        shadow = root / "shadow"
        (shadow / "mlx_lm").mkdir(parents=True, exist_ok=True)
        (shadow / "mlx_lm" / "__init__.py").write_text("raise SystemExit('the shadow copy was imported')\n")
        r = self.instrument(py, *common, SHADOW_PATH=str(shadow))
        self.assertEqual(r.returncode, 75, r.stderr)
        self.assertIn("does not load the installed mlx-lm", r.stderr)
        # two folders named at once
        r = self.instrument(py, *common, "--file", str(self.folder))
        self.assertEqual(r.returncode, 75)
        self.assertIn("name two folders", r.stderr)
        self.assertFalse(out.exists())

    def test_the_wall_clock_of_a_reply_starts_at_its_first_token(self):
        """With the prompt in it the two clocks of a reply disagree, and it gets no order (render_leaderboard.CLOCKS_APART)."""
        out = Path(self.tmp.name) / "wall.jsonl"
        r = self.instrument(self.venv_a / "bin" / "python", "--model-id", MODEL, "--revision", REV, "--task",
                            "short-chat", "--runs", "1", "--output", str(out), STUB_PROMPT_S="0.5", STUB_READ="periodic")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rec = json.loads(out.read_text().splitlines()[-1])
        self.assertGreaterEqual(rec["metrics"]["memorySampleCount"], 5)
        reply_s = 127 / rec["metrics"]["decodeTokensPerSecondWallClock"]
        self.assertGreater(reply_s, 0)
        self.assertLessEqual(reply_s, rec["conditions"]["launchWallSeconds"] - 0.499)

    def test_the_first_token_is_timed_as_in_the_test_app(self):
        """From handing the question over, so with the chat template and the tokenizer, to the first text. The package's own clock starts after both."""
        import prompt_clock
        out = Path(self.tmp.name) / "first.jsonl"
        for held in ("0", "3"):
            r = self.instrument(self.venv_a / "bin" / "python", "--model-id", MODEL, "--revision", REV, "--task", "short-chat", "--runs", "1", "--output", str(out),
                                STUB_TOKENS_S="0.2", STUB_PROMPT_S="1", STUB_REPLY_S="0.2", STUB_HELD_BACK=held)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            rec = json.loads(out.read_text().splitlines()[-1])
            m, wall = rec["metrics"], rec["conditions"]["launchWallSeconds"]
            package_ms = 1000 * m["promptTokenCount"] / m["promptTokensPerSecond"]
            self.assertGreaterEqual(m["firstTokenLatencyMS"], package_ms + 199)
            self.assertAlmostEqual(m["firstTokenLatencyMS"], 1200 + 200 * (1 + int(held)) / 128, delta=0.1)
            self.assertLessEqual(m["firstTokenLatencyMS"], 1000 * wall - 150, "the reply is not in it")
            reply_s = (127 - int(held)) / m["decodeTokensPerSecondWallClock"]      # the tokens after the first text
            self.assertGreater(reply_s, 0.19)
            self.assertLess(reply_s, 1, "the prompt is not in it")
        said = lambda stamp, runtime="mlx-lm", task="short-chat": prompt_clock.as_the_test_app({"harness_stamp": stamp, "runtime": runtime, "task": task})
        self.assertTrue(said(rec["metrics"]["harnessStamp"]))
        self.assertTrue(said("yardstick-mac-protocol-r3", "mlx-swift"))
        self.assertFalse(said(rec["metrics"]["harnessStamp"], task="native-benchmark-1024x256"))
        self.assertTrue(said("mlx-lm-mac-v1-2026-12-25", task="long-context-2048-gen256"), "one set of 2K texts had this clock already")
        for stamp in ("mlx-lm-mac-v1-2026-12-23", "", None):
            self.assertFalse(said(stamp), stamp)

    def test_the_launches_of_a_number_are_told_apart(self):
        """The records of one launch and of two, read as a number of the results page and held against another engine's."""
        import build_summary
        import test_same_state as fixture
        board, task = fixture.board, "long-context-1024-gen256"
        out, w4 = Path(self.tmp.name) / "launches.jsonl", {"groups": {k: {"width": "4", "weights": 1, "bpw": 4.5} for k in ("body", "embedding")}, "tied_head": True, "format": "mlx"}
        for launches in (1, 2):
            r = self.instrument(self.venv_a / "bin" / "python", "--model-id", MODEL, "--revision", REV, "--task", task,
                                "--runs", "3", "--output", str(out), STUB_PROMPT_S="0.1", STUB_REPLY_S="0.4")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            recs = [json.loads(line) for line in out.read_text().splitlines()]
            # as the summary holds them
            rows = [dict({k: "" if v is None else str(v) for k, v in build_summary.device_row(str(out), d, {}).items()}, source_record=d["id"]) for d in recs]
            self.assertEqual(len(rows), 4 * launches)
            self.assertEqual({x["text_check"] for x in rows}, {"PASS"})
            self.assertEqual([x["prefill_tps"] for x in rows], [str(d["metrics"]["prefillTokensPerSecond"]) for d in recs])
            number = board.arm_row(rows)
            launched = [x for x in board.launch_rows(rows, rows) if x["cold_run"] == "False"]
            self.assertEqual([len(x[board.COUNTED_PASSES]) for x in launched], [3] * launches)
            self.assertEqual({key for _, key in number["records"]}, {d["id"] for d in recs if d["conditions"]["runIndex"]}, "every pass after the first of each launch")
            self.assertEqual({board.pass_state(x) for x in launched}, {board.FULL_PASS})
            # the record names the folder of the snapshot, the test app names no file: it is one model, with one entry in the table of bits
            self.assertEqual({x["model_file"] for x in rows}, {REV})
            with unittest.mock.patch.object(board, "_known_bits", lambda: ({}, {(MODEL, ""): w4})):
                for times, ahead in ((0.5, 0), (2, 1)):
                    # the test app in the same set of runs, at half the speed and at twice the speed
                    app = [dict(x, runtime="mlx-swift", model_file="", **{k: str(float(x[k]) * times) for k in ("decode_tps", "decode_tps_wall", "reply_tps", "prefill_tps")}) for x in rows]
                    pair = ("mlx-lm", number), ("mlx-swift", board.arm_row(app))
                    for metric in ("decode_tps", "prefill_tps"):
                        self.assertEqual(board.order("mac", task, *pair, metric), (ahead, board.SAME_BITS), board.not_ranked("mac", task, *pair, metric))

    def test_the_output_beside_a_private_home(self):
        account = Path(self.tmp.name).resolve()
        home = account / "bench" / "home"
        output = str(home.parent / "out")
        pwd = unittest.mock.Mock()
        pwd.getpwuid.return_value.pw_dir = str(account)
        with unittest.mock.patch.dict(os.environ, HOME=str(home)), unittest.mock.patch.dict(sys.modules, pwd=pwd):
            self.assertEqual(mlxlm_mac.without_home([str(home / "model"), output, {"outputSample": output}]),
                             ["~/model", "~/bench/out", {"outputSample": output}])
            for text, seen in ((f"not in {account}.", "not in ~."), (f"{account}: no", "~: no"), (f"{account}+old/x", f"{account}+old/x"),
                               (f"{account}.old/x", f"{account}.old/x"), (f"cannot use {account}!", "cannot use ~!")):
                self.assertEqual(mlxlm_mac.without_home(text), seen)
        with unittest.mock.patch.dict(sys.modules, pwd=None):
            self.assertEqual(mlxlm_mac.without_home(str(Path.home())), "~")

    def test_no_record_names_the_home_folder(self):
        """Everything of the trial lies in the home folder: python, the packages, the repository, the model, the output; an error's text names it."""
        import build_summary
        home = Path(self.tmp.name).resolve()
        local, out = home / "my models" / "test-4bit", home / "out dir" / "home.jsonl"
        shutil.copytree(self.folder, local)
        for source, fails in ((["--revision", REV], False), (["--file", str(local)], False), (["--revision", REV], True)):
            env = {"STUB_FAIL_AT": str(self.calls(self.venv_a) + 2), "STUB_ERROR": f" in {home}/a.py, home {home}"} if fails else {}
            r = self.instrument(self.venv_a / "bin" / "python", "--model-id", MODEL, *source, "--task", "short-chat", "--runs", "1",
                                "--output", str(out), "--campaign-dir", str(out.parent), HOME=str(home), **env)
            self.assertEqual(r.returncode, int(fails), r.stdout + r.stderr)
        r = self.instrument(self.venv_a / "bin" / "python", "--model-id", MODEL, "--revision", "c" * 40, "--task", "short-chat", "--runs", "1",
                            "--output", str(out), "--campaign-dir", str(out.parent), HOME=str(home))
        self.assertIn("NOT STAGED", r.stderr)
        self.assertNotIn(home.name, r.stderr)
        text, recs = out.read_text(), [json.loads(line) for line in out.read_text().splitlines()]
        self.assertEqual([x["status"] for x in recs], ["ok"] * 5 + ["failed"])
        for words in (text, out.with_suffix(".log").read_text()):
            self.assertNotIn(home.name, words)
            self.assertIn("in ~/a.py, home ~", words)
        self.assertEqual([x["model"]["file"] for x in recs], [CACHED] * 2 + ["test-4bit"] * 2 + [CACHED] * 2)
        self.assertEqual([x["model"].get("hfRepoId") for x in recs], [MODEL] * 2 + [None] * 2 + [MODEL] * 2)
        self.assertEqual([x["provenance"]["modelFolder"] for x in recs], [x["model"]["file"] for x in recs])
        self.assertEqual(recs[0]["conditions"]["mlxPackageRoot"], "~/" + str((self.venv_a / "site").resolve().relative_to(home)))
        # a shell opens the command to the words that ran
        opened = subprocess.run(["bash", "-c", "printf '%s\\n' " + recs[2]["provenance"]["command"]], capture_output=True, text=True, env=dict(self.env, HOME=str(home)))
        self.assertEqual(opened.stdout.splitlines()[2:], ["--model-id", MODEL, "--file", str(local), "--task", "short-chat", "--runs", "1",
                                                          "--output", str(out), "--campaign-dir", str(out.parent)])
        # the summary reads a record of before in the same way: its model file is the folder's last name, the revision
        old = dict(recs[0], model={k: v for k, v in dict(recs[0]["model"], file=str(self.folder)).items() if k != "hfRepoId"})
        rows = [build_summary.device_row(str(out), x, {}) for x in (old, recs[0])]
        self.assertEqual(rows[0], rows[1])
        self.assertEqual(rows[1]["model_file"], REV)
        # the reply is the model's: nothing in it is changed
        said = str(Path.home())
        self.assertEqual(mlxlm_mac.without_home({"decodedText": said, "x": [said + "/a", said + "-b", 1]}), {"decodedText": said, "x": ["~/a", said + "-b", 1]})

    def test_no_record_names_another_program(self):
        """The programs busy beside a run are one sum in the record, and the summary reads the same share from it."""
        import build_summary
        out = Path(self.tmp.name) / "beside.jsonl"
        r = self.instrument(self.venv_a / "bin" / "python", "--model-id", MODEL, "--revision", REV, "--task", "short-chat", "--runs", "1",
                            "--output", str(out), "--campaign-dir", str(out.parent))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rec = json.loads(out.read_text().splitlines()[-1])
        busy = ["Some App (Helper):31.5%", "syncd:22%"]
        for others, said, cores in ((busy, ["other programs:53.5%"], 0.535), ([], [], 0), (None, None, None)):
            one = json.loads(json.dumps(rec))
            one["conditions"].pop("busyOthers", None)
            if others is not None:
                one["conditions"]["busyOthers"] = others
            for when in ("hostBefore", "hostAfter"):
                one["provenance"][when]["others"] = others
            out.write_text("")
            mlxlm_mac.write_record(one, out)
            got = json.loads(out.read_text())
            self.assertNotRegex(out.read_text(), "Some App|syncd")
            self.assertEqual([got["conditions"].get("busyOthers"), *(got["provenance"][w]["others"] for w in ("hostBefore", "hostAfter"))], [said] * 3)
            self.assertEqual([build_summary.beside_cores_of(x) for x in (one, got)], [cores, cores])
            # another program may hand over a record that has this form already: nothing of it changes, the repository least of all
            self.assertEqual(got["model"]["file"], CACHED)
            out.write_text("")
            mlxlm_mac.write_record(got, out)
            self.assertEqual(json.loads(out.read_text()), got)
        self.assertIsNone(mlxlm_mac.sum_only(["a:3%", "a 24.3 %"]), "an entry of another form is not a quiet Mac")

    def test_failed_run_stays(self):
        """A run that raises stays in the capture as a failed record; the cell exits 1."""
        out = Path(self.tmp.name) / "fail.jsonl"
        before = self.calls(self.venv_a)
        r = self.instrument(self.venv_a / "bin" / "python", "--model-id", MODEL, "--revision", REV, "--task",
                            "short-chat", "--runs", "3", "--output", str(out), STUB_FAIL_AT=str(before + 3))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        recs = [json.loads(line) for line in out.read_text().splitlines()]
        self.assertEqual([x["status"] for x in recs], ["ok", "ok", "failed"], "the first pass and run 1 ok, run 2 raised")
        self.assertIn("run raised: RuntimeError: stand-in engine error", recs[2]["conditions"]["protocolFlags"][-1])
        self.assertEqual(recs[2]["conditions"]["runIndex"], 2)
        self.assertEqual(r.stderr.count("sampler exited"), 1)
        self.assertIn("pass did not finish", recs[2]["conditions"]["memoryBasis"])
        self.assertNotIn("memoryPeakDuringDecodeMB", recs[2]["metrics"])
        for key in ("decodeTokensPerSecond", "generatedTokenCount", "decodeTokensPerSecondWallClock"):
            self.assertNotIn(key, recs[2]["metrics"])
        self.assertEqual(recs[0]["metrics"]["generatedTokenCount"], 128, "short-chat's budget")
        # a first pass that raises: one failed record, no run after it
        out2 = Path(self.tmp.name) / "fail-first.jsonl"
        before = self.calls(self.venv_a)
        r = self.instrument(self.venv_a / "bin" / "python", "--model-id", MODEL, "--revision", REV, "--task",
                            "short-chat", "--runs", "2", "--output", str(out2), STUB_FAIL_AT=str(before + 1))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        recs = [json.loads(line) for line in out2.read_text().splitlines()]
        self.assertEqual([(x["status"], x["conditions"]["runIndex"], x["metrics"]["coldRun"]) for x in recs], [("failed", 0, True)])
        self.assertIn("first pass raised", recs[0]["conditions"]["protocolFlags"][-1])
        import run_flags
        self.assertEqual(run_flags.lookup("first pass raised"), (run_flags.ENDS, run_flags.RUN_ENDED))

    def test_refusals(self):
        out = Path(self.tmp.name) / "refuse.jsonl"
        common = ["--model-id", MODEL, "--revision", REV, "--task", "short-chat", "--runs", "1", "--output", str(out)]
        # the 0.33.0 interpreter on the pinned line, and the pinned one on the beside line: nothing runs
        for python, extra in ((self.venv_b / "bin" / "python", []), (self.venv_a / "bin" / "python", ["--beside", "0.33.0"])):
            r = self.instrument(python, *common, *extra)
            self.assertEqual(r.returncode, 75, r.stderr)
            self.assertIn("not the registered environment", r.stderr)
        # a library that is not the registered build
        lib = self.venv_a / "site" / "mlx" / "lib" / "libmlx.dylib"
        good = lib.read_bytes()
        lib.write_bytes(good + b"x")
        try:
            r = self.instrument(self.venv_a / "bin" / "python", *common)
            self.assertEqual(r.returncode, 75)
            self.assertIn("libmlx.dylib sha256", r.stderr)
        finally:
            lib.write_bytes(good)
        # a folder that is not staged
        r = self.instrument(self.venv_a / "bin" / "python", *common[:2], "--revision", "b" * 40, *common[4:])
        self.assertEqual(r.returncode, 75)
        self.assertIn("not staged", r.stderr)
        self.assertFalse(out.exists(), "a refused cell writes no record")
        # the interpreter the registry names
        r = self.instrument(sys.executable, "--print-python", "--beside", "0.33.0")
        self.assertEqual(r.stdout.strip(), str(self.venv_b / "bin" / "python"))

    def test_mac_attention_setting(self):
        import prompt_clock
        import render_leaderboard as board

        model, key = "mlx-community/Gemma-4-E2B-it-4bit", "MLX_SDPA_D512_MIN_KL"
        task = "long-context-1024-gen256"
        cells = Path(self.tmp.name) / "attention.cells"
        cells.write_text(f"mac mlx-lm {model} {task} file={self.folder} runs=1\n")
        env = dict(self.env, CAMPAIGN="attention", STUB_EXPECT_SDPA="1000000")
        env.pop(key, None)
        cmd = ["bash", str(self.repo / "scripts/bench_matrix_mac.sh"), "run", str(cells), "--dry-run"]
        dry = subprocess.run(cmd, capture_output=True, text=True, env=env)
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn(f"{key}=1000000", dry.stdout)
        out = Path(self.tmp.name) / "attention.jsonl"
        args = ["--model-id", model, "--file", str(self.folder), "--task", task, "--runs", "1", "--output", str(out)]
        run = subprocess.run([str(self.venv_a / "bin/python"), str(self.repo / "scripts/mlxlm_mac.py"), *args],
                             capture_output=True, text=True, env=env)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        first, later = map(json.loads, out.read_text().splitlines())
        for rec in (first, later):
            stamp = mlxlm_mac.STAMP + board.MLX_VARIABLE["gemma-4-e2b"]
            self.assertEqual(rec["conditions"]["engineSettings"][key], "1000000")
            self.assertEqual((rec["harnessStamp"], rec["metrics"]["harnessStamp"]), (stamp, stamp))
            self.assertTrue(prompt_clock.as_the_test_app(dict(runtime="mlx-lm", task=task, harness_stamp=stamp)))

    def test_matrix_in_turns(self):
        """Neighbouring rows with one turns= label run forwards and then backwards, the rows around them once."""
        cells = Path(self.tmp.name) / "turns.cells"
        long = f"mac mlx-lm {MODEL} long-context-1024-gen256 revision={REV} runs=2"
        short = f"mac mlx-lm {MODEL} short-chat revision={REV} runs=2"
        cells.write_text(f"{short}\n{long} turns=x\n{long} beside=0.33.0 turns=x\n{short} beside=0.33.0\n")
        run = subprocess.run(["bash", str(self.repo / "scripts" / "bench_matrix_mac.sh"), "run", str(cells)],
                             capture_output=True, text=True, env=dict(self.env, CAMPAIGN="turns"))
        self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-3000:])
        order = re.findall(r"CELL mlx-lm( beside=\S+)? / \S+ / (\S+) runs=2 round=(\d)", run.stdout)
        a, b = ("", "long-context-1024-gen256"), (" beside=0.33.0", "long-context-1024-gen256")
        self.assertEqual(order, [("", "short-chat", "1"), (*a, "1"), (*b, "1"), (*b, "2"), (*a, "2"),
                                 (" beside=0.33.0", "short-chat", "1")])
        camp = self.repo / "results" / "raw" / "turns"
        self.addCleanup(shutil.rmtree, camp)  # The next test reads all campaigns of the shared checkout.
        self.assertEqual(sorted(len(p.read_text().splitlines()) for p in camp.glob("*.jsonl")), [3, 3, 6, 6])   # the first pass of a launch is a record too
        if sys.platform.startswith("linux"):    # the runner names the machine in the records of the programs beside yardstick too
            self.assertEqual({json.loads(line).get("unit") for p in camp.glob("*.jsonl") for line in p.read_text().splitlines()}, {which_unit.this_computer()})
        self.assertIn("turns: x rows=2 launches-per-row=2 gate=off", (camp / "session_provenance.txt").read_text())
        for text, words in ((f"{long} turns=x\n{short}\n{long} beside=0.33.0 turns=x\n", "do not stand next to each other"),
                            (f"{long} turns=x\n{short}\n", "in turns with what?"),
                            (f"{long} turns=x\n{short} turns=x\n", "not of one task"),
                            (f"{long} turns=x\n{long} beside=0.33.0 turns=x\n", None)):
            cells.write_text(text)
            errors = [e for e in validate_cells.validate_file(str(cells))[0] if "turns" in e]
            self.assertEqual([words in e for e in errors] if words else errors, [True] if words else [])

    def test_matrix_two_versions(self):
        """Two versions of one model in one session through the Mac runner, ROUNDS=2: each line runs in its own
        venv, into its own capture file, and stamps its version."""
        cells = Path(self.tmp.name) / "two.cells"
        base = f"mac mlx-lm {MODEL} long-context-1024-gen256 revision={REV} runs=2"
        cells.write_text(f"{base}\n{base} beside=0.33.0\nmac apple-fm {MODEL} short-chat beside=1.0\n")
        runner = self.repo / "scripts" / "bench_matrix_mac.sh"
        calls_dry = (self.calls(self.venv_a), self.calls(self.venv_b))
        dry = subprocess.run(["bash", str(runner), "run", str(cells), "--dry-run"], capture_output=True, text=True,
                             env=dict(self.env, CAMPAIGN="dry"))
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertEqual((self.calls(self.venv_a), self.calls(self.venv_b)), calls_dry, "a dry run generates nothing")
        self.assertIn("DRY-RUN mlx-lm 0.32.5 (pinned)", dry.stdout)
        self.assertIn("DRY-RUN mlx-lm 0.33.0 (beside)", dry.stdout)
        self.assertFalse((self.repo / "results" / "raw" / "dry").exists() and
                         list((self.repo / "results" / "raw" / "dry").glob("*.jsonl")), "a dry run writes no capture")
        calls_before = (self.calls(self.venv_a), self.calls(self.venv_b))
        run = subprocess.run(["bash", str(runner), "run", str(cells)], capture_output=True, text=True,
                             env=dict(self.env, CAMPAIGN="two", ROUNDS="2"))
        self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-3000:])
        # per venv: 2 rounds x (the first pass + 2 runs) generations, the dry run none
        self.assertEqual((self.calls(self.venv_a) - calls_before[0], self.calls(self.venv_b) - calls_before[1]), (6, 6))
        self.assertIn("yardstick: not needed", run.stdout)
        camp = self.repo / "results" / "raw" / "two"
        self.assertIn("beside-not-supported", (camp / "SKIPPED.txt").read_text())
        self.assertFalse((camp / "FAILURES.txt").exists(), (camp / "FAILURES.txt").read_text()
                         if (camp / "FAILURES.txt").exists() else "")
        captures = sorted(p.name for p in camp.glob("*.jsonl"))
        self.assertEqual(len(captures), 2, captures)
        import dashboard_job  # this checkout's (the staged copy differs only in its registries)
        from render_dashboard import load_cells
        names = sorted(dashboard_job.mac_capture_name(c) for c in load_cells(str(cells))
                       if c["runtime"] == "mlx-lm")
        self.assertEqual(captures, names, "the runner's capture names are the ones the weekly job expects")
        schema = json.loads((REPO / "schema" / "result.v1.json").read_text())
        try:
            from jsonschema import Draft7Validator
        except ImportError:
            Draft7Validator = None
        for name in captures:
            recs = [json.loads(line) for line in (camp / name).read_text().splitlines()]
            beside = "_beside0_33_0_" in name
            self.assertEqual([(x["conditions"]["runIndex"], x["metrics"]["coldRun"], x["conditions"]["passState"]) for x in recs],
                             [(0, True, "first pass"), (1, False, "after a full pass"), (2, False, "after a full pass")] * 2)
            for rec in recs:
                self.assertEqual(rec["runtime"], "mlx-lm")
                self.assertEqual(rec["engineVersion"], "0.33.0" if beside else "0.32.5")
                self.assertEqual(rec["conditions"]["engines"]["mlx"], rec["engineVersion"])
                self.assertEqual(rec["conditions"]["engines"]["mlx-metal"], rec["engineVersion"])
                self.assertEqual(rec["conditions"]["engines"]["mlx-lm"], "0.32.2")
                self.assertEqual(rec["conditions"]["versionSlot"], "beside" if beside else "pinned")
                self.assertEqual(rec["conditions"]["mlxPackageRoot"],
                                 str((self.venv_b if beside else self.venv_a) / "site").replace(str(Path.home()) + "/", "~/", 1))
                self.assertAlmostEqual(rec["metrics"]["decodeTokensPerSecond"], 110.0 if beside else 100.0, places=6)
                self.assertAlmostEqual(rec["metrics"]["prefillTokensPerSecond"], 1100.0 if beside else 1000.0, places=6)
                # the stand-in allocates 1,500 MB per generation: the high-water of one run only when reset before it
                self.assertEqual(rec["metrics"]["memoryPeakAllocatedMB"], 1500.0)
                self.assertEqual(rec["metrics"]["generatedTokenCount"], 256, "the stop token does not end the run")
                self.assertEqual(rec["conditions"]["firstStopIndex"], 10)
                self.assertEqual(rec["model"], {"id": MODEL, "quantization": "mlx-affine-4bit-g64", "file": CACHED, "hfRepoId": MODEL,
                                                "hfRevision": REV, "sha256": measured_files.folder_key(self.folder)})
                self.assertEqual(rec["status"], "ok", rec["conditions"].get("protocolFlags"))
                self.assertEqual(rec["conditions"]["promptVersion"], "noref-2026-10-19")
                self.assertEqual(rec["conditions"]["chatTemplate"], "jinja")
                self.assertEqual(rec["conditions"]["thinking"], "template-default")
                self.assertNotIn("schemaCheck", rec["provenance"])
                if Draft7Validator:
                    self.assertEqual(list(Draft7Validator(schema).iter_errors(rec)), [])
        # the table's columns are filled from these records: the prompt speed too, for each version its own
        import build_summary
        summary, count = build_summary.build_device([str(camp.parent)], str(self.repo / "summary"))
        with open(summary, newline="", encoding="utf-8") as fh:
            rows = [r for r in csv.DictReader(fh) if r["runtime"] == "mlx-lm"]
        self.assertEqual((count, len(rows)), (12, 12))
        for row in rows:
            speed = 110.0 if row["engine_version"] == "0.33.0" else 100.0
            self.assertEqual([round(float(row[k] or 0), 6) for k in ("prefill_tps", "decode_tps")], [10 * speed, speed], row["engine_version"])
        # the weekly job tells the beside capture from the pinned one by its name
        for name in captures:
            self.assertEqual(dashboard_job.is_beside_capture("mac", "mlx-lm", MODEL, "long-context-1024-gen256",
                                                             str(camp / name)), "_beside0_33_0_" in name)

    def test_long_matrix_gate_retries_the_warm_passes(self):
        import dashboard_job
        from render_dashboard import load_cells

        task = "long-context-31744-gen256"
        cells = Path(self.tmp.name) / "gate.cells"
        cells.write_text(f"mac mlx-lm {MODEL} {task} revision={REV} runs=2\n")
        env = dict(self.env, CAMPAIGN="long-gate", GATE_RETRY="1", GATE_COOLDOWN="0", ROUNDS="1",
                   STUB_SLOW_AT=str(self.calls(self.venv_a) + 3))
        cmd = ["bash", str(self.repo / "scripts/bench_matrix_mac.sh"), "run", str(cells)]
        run = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("gate: SPREAD", run.stdout)
        capture = self.repo / "results/raw/long-gate" / dashboard_job.mac_capture_name(load_cells(cells)[0])
        self.addCleanup(shutil.rmtree, capture.parent)
        self.assertEqual(len(capture.read_text().splitlines()), 3)
        quarantine = capture.with_suffix(".jsonl.attempt1")
        self.assertEqual(len(quarantine.read_text().splitlines()), 3)
        self.assertFalse((capture.parent / "FLAGGED.txt").is_file())

    def test_long_matrix_timeout_and_resume(self):
        import dashboard_job
        import session_check
        from render_dashboard import load_cells

        root = Path(self.tmp.name)
        task = "long-context-32768-gen256"
        cells = root / "long.cells"
        cells.write_text(f"mac mlx-lm {MODEL} {task} revision={REV} runs=1 beside=0.33.0 cooldown=0\n")
        env = dict(self.env, BENCH_RAW_ROOT=str(root / "custom-raw"), GATE_RETRY="1", GATE_COOLDOWN="0", ROUNDS="2")
        # Use the real checkout's checker and summary, with the staged shell runner and package registries.
        driver = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
import run_mac_matrix
run_mac_matrix.RUNNER = Path(sys.argv.pop(1))
sys.exit(run_mac_matrix.main())
"""
        cmd = [sys.executable, "-c", driver, str(SCRIPTS), str(self.repo / "scripts/bench_matrix_mac.sh"),
               str(cells), "--campaign", "long"]
        capture = root / "custom-raw" / "long" / dashboard_job.mac_capture_name(load_cells(cells)[0])
        calls = self.calls(self.venv_b)
        cut = subprocess.run(cmd, env=dict(env, CELL_TIMEOUT="3", STUB_HANG_AT=str(calls + 4)),
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(cut.returncode, 0, cut.stdout + cut.stderr)
        self.assertIn("exit=124", cut.stdout)
        self.assertIn("cooldown 0s", cut.stdout)
        first = [json.loads(line) for line in capture.read_text().splitlines()]
        self.assertEqual([r["conditions"]["runIndex"] for r in first], [0, 1])
        failure = (capture.parent / "FAILURES.txt").read_text().strip()
        self.assertIn(f"beside=0.33.0 capture={capture.name}", failure)
        self.assertEqual(session_check.Check.cell_records(failure, [(str(capture), r) for r in first]), 2)
        wrong = capture.with_name(capture.stem[:-12] + "b" * 12 + capture.suffix)
        self.assertEqual(session_check.Check.cell_records(failure, [(str(wrong), first[0])]), 0)

        resumed = subprocess.run(cmd + ["--summary-dir", str(root / "long-summary")], env=env,
                                 capture_output=True, text=True, timeout=90)
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        self.assertIn("already captured", resumed.stdout)
        recs = [json.loads(line) for line in capture.read_text().splitlines()]
        self.assertEqual([r["conditions"]["runIndex"] for r in recs], [0, 1, 0, 1])
        self.assertEqual([r["id"] for r in recs[:2]], [r["id"] for r in first[:2]])
        prompt = (self.repo / "prompts/text" / f"{task}.txt").read_text()
        expected = 1 + len("<bos><user>" + prompt + "<model>") // 4
        self.assertEqual([r["metrics"]["promptTokenCount"] for r in recs], [expected] * 4)
        self.assertTrue(all(r["metrics"]["generatedTokenCount"] == 256 for r in recs))
        self.assertEqual(list(capture.parent.glob("*.jsonl*")), [capture])
        with (root / "long-summary/device-runs.csv").open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([(r["task"], r["cold_run"]) for r in rows], [(task, state) for state in ("True", "False") * 2])
        gate = subprocess.run([sys.executable, str(SCRIPTS / "cell_gate.py"), "--basis", "warm", "--runs", "2",
                               "--jsonl", str(capture)], capture_output=True, text=True)
        self.assertEqual((gate.returncode, gate.stdout.strip()), (0, "OK"))

    def test_session_check_pin(self):
        import session_check
        lock = json.loads((REPO / "environment.lock.json").read_text())
        pin, src = session_check.registry_pin("mac", "mlx-lm", {}, lock, "2026-12-23")
        self.assertEqual(pin, "0.32.5", src)


if __name__ == "__main__":
    unittest.main()
