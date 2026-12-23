#!/usr/bin/env python3
"""Contract checks of the mlx-lm arm, MLX in two versions in one session: scripts/mlxlm_mac.py, its
bench_matrix_mac.sh dispatch, validate_cells.py rows, dashboard_job capture names and session_check's pin.
Stand-in mlx / mlx_lm packages in two stand-in venvs; no GPU, no model, no network (runs on Linux).

  python3 scripts/test_mlxlm_mac.py
"""
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
import mlxlm_mac  # noqa: E402
import validate_cells  # noqa: E402

REV = "a" * 40
MODEL = "mlx-community/test-model-4bit"
LIBS = ("mlx/core.cpython-314-darwin.so", "mlx/lib/libmlx.dylib", "mlx/lib/mlx.metallib")

CORE_STUB = '''
_peak = [0]
def _allocate(n):  # the stand-in engine allocates while it generates
    _peak[0] += n
def reset_peak_memory():
    _peak[0] = 0
def get_peak_memory():
    return _peak[0]
'''

LM_STUB = '''
import os
from types import SimpleNamespace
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
        return [1] + [3 + i % 50 for i in range(len(text.split()))]
    def decode(self, toks):
        return " ".join(WORDS[t % len(WORDS)] for t in toks)

def load(path):
    assert os.environ.get("HF_HUB_OFFLINE") == "1"
    return object(), Tokenizer()

def stream_generate(model, tokenizer, prompt, max_tokens, prefill_step_size):
    calls = os.path.join(os.path.dirname(__file__), "calls.txt")
    with open(calls, "a") as fh:
        fh.write("call\\n")
    n = sum(1 for _ in open(calls))
    if os.environ.get("STUB_FAIL_AT") and n == int(os.environ["STUB_FAIL_AT"]):
        raise RuntimeError("stand-in engine error")
    import mlx.core
    mlx.core._allocate(1500000000)
    for i in range(max_tokens):
        tok = 2 if i == 10 else 3 + (i * 7) % 200
        if tok in tokenizer.eos_token_ids:
            return
        yield SimpleNamespace(token=tok, prompt_tokens=len(prompt), prompt_tps=1000.0 * SPEED,
                              generation_tokens=i + 1, generation_tps=100.0 * SPEED)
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
    py.write_text(f'#!/bin/sh\nPYTHONPATH="${{SHADOW_PATH:+$SHADOW_PATH:}}{site}" exec "{sys.executable}" "$@"\n')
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
                           (f"mac mlx-lm {MODEL} long-context-2048-gen256 revision={REV}", "v1 tasks"),
                           (f"android mlx-lm {MODEL} short-chat revision={REV}", "Mac-only")):
            errors, _ = self.check(line)
            self.assertTrue(any(want in e for e in errors), (line, errors))
        _, rows = self.check(f"mac llama.cpp {MODEL} short-chat beside=b13368")
        self.assertEqual(len(rows), 0, "other Mac runtimes' beside rows stay dropped")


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
        cls.folder = hf_snapshot(root)
        # The runner refuses to start beside a heavy export: a stand-in ps keeps this host's own jobs out of the test.
        ps = root / "bin" / "ps"
        ps.parent.mkdir()
        ps.write_text('#!/bin/sh\ncase "$1" in -Awwo) echo "S init" ;; *) echo "0.0 1 0 init" ;; esac\n')
        ps.chmod(0o755)
        cls.env = dict(os.environ, HF_HUB_CACHE=str(root / "hub"), BASE_COOLDOWN="0", GATE_RETRY="0",
                       GUARD_WAIT="0", PATH=f"{ps.parent}:{os.environ['PATH']}")
        for key in [k for k in cls.env if k.startswith("MLXLM_PYTHON") or k == "BENCH_EXTRA_PINS"]:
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

    def test_failed_run_stays(self):
        """A run that raises stays in the capture as a failed record; the cell exits 1."""
        out = Path(self.tmp.name) / "fail.jsonl"
        before = self.calls(self.venv_a)
        r = self.instrument(self.venv_a / "bin" / "python", "--model-id", MODEL, "--revision", REV, "--task",
                            "short-chat", "--runs", "3", "--output", str(out), STUB_FAIL_AT=str(before + 3))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        recs = [json.loads(line) for line in out.read_text().splitlines()]
        self.assertEqual([x["status"] for x in recs], ["ok", "failed"], "warm-up, run 1 ok, run 2 raised")
        self.assertIn("run raised: RuntimeError: stand-in engine error", recs[1]["conditions"]["protocolFlags"][-1])
        self.assertEqual(recs[1]["conditions"]["runIndex"], 2)
        for key in ("decodeTokensPerSecond", "generatedTokenCount", "decodeTokensPerSecondWallClock"):
            self.assertNotIn(key, recs[1]["metrics"])
        self.assertEqual(recs[0]["metrics"]["generatedTokenCount"], 128, "short-chat's budget")
        # a warm-up that raises: one failed record, no timed run
        out2 = Path(self.tmp.name) / "fail-warmup.jsonl"
        before = self.calls(self.venv_a)
        r = self.instrument(self.venv_a / "bin" / "python", "--model-id", MODEL, "--revision", REV, "--task",
                            "short-chat", "--runs", "2", "--output", str(out2), STUB_FAIL_AT=str(before + 1))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        recs = [json.loads(line) for line in out2.read_text().splitlines()]
        self.assertEqual([(x["status"], x["conditions"]["runIndex"]) for x in recs], [("failed", 0)])
        self.assertIn("warm-up raised", recs[0]["conditions"]["protocolFlags"][-1])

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

    def test_matrix_two_versions(self):
        """Two versions of one model in one session through the Mac runner, ROUNDS=2: each line runs in its own
        venv, into its own capture file, and stamps its version."""
        cells = Path(self.tmp.name) / "two.cells"
        base = f"mac mlx-lm {MODEL} long-context-1024-gen256 revision={REV} runs=2"
        cells.write_text(f"{base}\n{base} beside=0.33.0\nmac llama.cpp {MODEL} short-chat beside=b13368\n")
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
        # per venv: 2 rounds x (1 warm-up + 2 timed runs) generations, the dry run none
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
            self.assertEqual(len(recs), 4, "2 runs x 2 rounds")
            for rec in recs:
                self.assertEqual(rec["runtime"], "mlx-lm")
                self.assertEqual(rec["engineVersion"], "0.33.0" if beside else "0.32.5")
                self.assertEqual(rec["conditions"]["engines"]["mlx"], rec["engineVersion"])
                self.assertEqual(rec["conditions"]["engines"]["mlx-metal"], rec["engineVersion"])
                self.assertEqual(rec["conditions"]["engines"]["mlx-lm"], "0.32.2")
                self.assertEqual(rec["conditions"]["versionSlot"], "beside" if beside else "pinned")
                self.assertEqual(rec["conditions"]["mlxPackageRoot"],
                                 str((self.venv_b if beside else self.venv_a) / "site"))
                self.assertAlmostEqual(rec["metrics"]["decodeTokensPerSecond"], 110.0 if beside else 100.0, places=6)
                self.assertAlmostEqual(rec["metrics"]["prefillTokensPerSecond"], 1100.0 if beside else 1000.0, places=6)
                # the stand-in allocates 1,500 MB per generation: the high-water of one run only when reset before it
                self.assertEqual(rec["metrics"]["memoryPeakAllocatedMB"], 1500.0)
                self.assertEqual(rec["metrics"]["generatedTokenCount"], 256, "the stop token does not end the run")
                self.assertEqual(rec["conditions"]["firstStopIndex"], 10)
                self.assertFalse(rec["metrics"]["coldRun"])
                self.assertEqual(rec["model"], {"id": MODEL, "quantization": "mlx-affine-4bit-g64",
                                                "file": str(self.folder), "hfRevision": REV})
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
        self.assertEqual((count, len(rows)), (8, 8))
        for row in rows:
            speed = 110.0 if row["engine_version"] == "0.33.0" else 100.0
            self.assertEqual([round(float(row[k] or 0), 6) for k in ("prefill_tps", "decode_tps")], [10 * speed, speed], row["engine_version"])
        # the weekly job tells the beside capture from the pinned one by its name
        for name in captures:
            self.assertEqual(dashboard_job.is_beside_capture("mac", "mlx-lm", MODEL, "long-context-1024-gen256",
                                                             str(camp / name)), "_beside0_33_0_" in name)

    def test_session_check_pin(self):
        import session_check
        lock = json.loads((REPO / "environment.lock.json").read_text())
        pin, src = session_check.registry_pin("mac", "mlx-lm", {}, lock, "2026-12-23")
        self.assertEqual(pin, "0.32.5", src)


if __name__ == "__main__":
    unittest.main()
