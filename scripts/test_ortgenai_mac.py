#!/usr/bin/env python3
"""Contract checks of scripts/ortgenai_mac.py's staging, --overlay and first token (no engine, no model download).

  python3 scripts/test_ortgenai_mac.py
"""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ortgenai_mac  # noqa: E402

CONFIG = {"model": {"decoder": {"session_options": {"log_id": "onnxruntime-genai", "provider_options": []},
                                "filename": "model.onnx"},
                    "eos_token_id": [151645, 151643]},
          "search": {"max_length": 40960, "past_present_share_buffer": True, "top_p": 0.95}}


def hf_like_folder(root, external_data):
    """A GenAI folder laid out like the HF cache: snapshot entries are links into a blob store, and
    model.onnx / model.onnx.data resolve into two different directories (the r4-mac 4B WebGPU case)."""
    store_a, store_b, blobs = root / "store" / "33", root / "store" / "0c", root / "blobs"
    folder = root / "snapshots" / ("0" * 40) / "onnxruntime" / "cpu"
    for d in (store_a, store_b, blobs, folder):
        d.mkdir(parents=True)
    contents = {"genai_config.json": json.dumps(CONFIG).encode(), "model.onnx": b"onnx-bytes",
                "tokenizer.json": b"{}"}
    if external_data:
        contents["model.onnx.data"] = b"\x00" * 4096
    for name, data in contents.items():
        real = (store_b if name == "model.onnx.data" else store_a) / name
        real.write_bytes(data)
        (blobs / name).symlink_to(real)
        (folder / name).symlink_to(blobs / name)
    return folder, contents


class FakeEngine:
    """onnxruntime_genai for the worker: every step takes a known time, and the first token has no text."""
    __version__, __commit__ = "0", "0"
    Config = GeneratorParams = staticmethod(lambda *a: types.SimpleNamespace(set_search_options=lambda **k: None))
    disable_telemetry_events = staticmethod(lambda: None)

    @staticmethod
    def Model(config):
        return types.SimpleNamespace(device_type=ortgenai_mac.DEVICE_TYPES["cpu"])

    class Tokenizer:
        def __init__(self, model):
            self.create_stream = lambda: types.SimpleNamespace(decode=lambda token: "" if token == 1 else "Hi")
            self.encode = lambda text: [5] * 20
            self.decode = lambda tokens: "Hi" * len(tokens)

        def apply_chat_template(self, messages, add_generation_prompt):
            time.sleep(.01)
            return messages

    class Generator:
        def __init__(self, model, params):
            time.sleep(.02)
            self.n = 0

        append_tokens = staticmethod(lambda ids: time.sleep(.005))
        is_done = staticmethod(lambda: False)
        token_count = staticmethod(lambda: 0)

        def generate_next_token(self):
            time.sleep(.005)
            self.n += 1

        def get_next_tokens(self):
            return [self.n]


class FirstTextTests(unittest.TestCase):
    def test_the_worker_times_a_run_from_its_prompt_to_its_first_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = Path(tmp) / "result.json"
            (Path(tmp) / "genai_config.json").write_text(json.dumps(CONFIG))
            args = types.SimpleNamespace(timeout=60, worker_result=result, telemetry="off", backend="cpu", model_dir=Path(tmp),
                                         task="short-chat", runs=2, context_tokens=2048)
            with patch.dict(sys.modules, onnxruntime_genai=FakeEngine), patch.dict(os.environ, ORT_DISABLE_TELEMETRY="1"), \
                    patch.object(ortgenai_mac, "loaded_images", lambda name: []), \
                    patch.object(sys, "stdin", io.StringIO("GO\nNEXT\nGO\nEXIT\n")), redirect_stdout(io.StringIO()):
                rc = ortgenai_mac.worker(args)
            data = json.loads(result.read_text())
        self.assertEqual((rc, data["promptTokenCount"], len(data["runs"])), (0, 20, 2), data.get("error"))
        for run in data["runs"]:
            self.assertGreaterEqual(run["promptSeconds"], .01)
            self.assertGreaterEqual(run["generatorSeconds"], .02)
            self.assertGreaterEqual(run["firstTextSeconds"], .015)  # the prompt pass and two picks: the first has no text
            engine = (run["prefillSeconds"] + run["firstStepSeconds"]) * 1000
            self.assertGreaterEqual(ortgenai_mac.first_text_ms(run), engine + 35)

    def test_a_reply_without_text_has_no_first_text(self):
        self.assertIsNone(ortgenai_mac.first_text_ms({"promptSeconds": 1, "generatorSeconds": 1, "firstTextSeconds": None}))


class StagingTests(unittest.TestCase):
    def test_resolve_folder_offline(self):
        def snapshot_download(model_id, *, revision, allow_patterns, local_files_only):
            calls.append((model_id, revision, allow_patterns, local_files_only))
            if missing:
                raise FileNotFoundError("no snapshot")
            return snap

        hub = types.SimpleNamespace(snapshot_download=snapshot_download)
        calls, missing = [], False
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, huggingface_hub=hub), \
                patch.dict(os.environ):
            folder, _ = hf_like_folder(Path(tmp), external_data=False)
            snap = folder.parents[1]
            args = ("org/model", "onnxruntime/cpu", snap.name)
            for flag in ("1", "TRUE", "yes", "On", "0", "false", ""):
                os.environ["HF_HUB_OFFLINE"] = flag
                self.assertEqual(ortgenai_mac.resolve_folder(*args), folder)
                self.assertEqual(calls[-1], (args[0], args[2], [args[1] + "/*"], flag not in ("0", "false", "")))

            os.environ["HF_HUB_OFFLINE"] = "1"
            (folder / "model.onnx").unlink()
            for missing in (False, True):  # incomplete folder, then no snapshot at all
                with self.assertRaises(SystemExit) as exc:
                    ortgenai_mac.resolve_folder(*args)
                self.assertEqual(str(exc.exception), f"Offline: org/model@{snap.name}/onnxruntime/cpu missing or incomplete in HF cache")
                self.assertIsNone(ortgenai_mac.resolve_folder(*args, local_only=True))
                self.assertTrue(calls[-1][-1])

    def test_deep_merge_merges_dicts_and_replaces_everything_else(self):
        merged = ortgenai_mac.deep_merge(CONFIG, {
            "model": {"decoder": {"session_options": {"intra_op_num_threads": 12,
                                                      "provider_options": [{"webgpu": {"enableGraphCapture": "1"}}]}}},
            "search": {"past_present_share_buffer": False}})
        options = merged["model"]["decoder"]["session_options"]
        self.assertEqual(options["intra_op_num_threads"], 12)
        self.assertEqual(options["log_id"], "onnxruntime-genai")
        self.assertEqual(options["provider_options"], [{"webgpu": {"enableGraphCapture": "1"}}])
        self.assertEqual(merged["model"]["eos_token_id"], [151645, 151643])
        self.assertEqual(merged["model"]["decoder"]["filename"], "model.onnx")
        self.assertIs(merged["search"]["past_present_share_buffer"], False)
        self.assertEqual(merged["search"]["max_length"], 40960)
        self.assertNotIn("intra_op_num_threads", CONFIG["model"]["decoder"]["session_options"])  # base untouched

    def test_staging_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain, _ = hf_like_folder(Path(tmp) / "a", external_data=False)
            linked, _ = hf_like_folder(Path(tmp) / "b", external_data=True)
            self.assertIsNone(ortgenai_mac.staging_reason(plain, None))
            self.assertEqual(ortgenai_mac.staging_reason(plain, {"search": {}}), "genai_config overlay")
            self.assertEqual(ortgenai_mac.staging_reason(linked, None), "external data behind links")

    def test_stage_folder_gives_real_files_in_one_dir_and_leaves_the_cache_alone(self):
        overlay = {"model": {"decoder": {"session_options": {"intra_op_num_threads": 16}}}}
        with tempfile.TemporaryDirectory() as tmp:
            folder, contents = hf_like_folder(Path(tmp), external_data=True)
            before = {p.name: (p.resolve(), p.resolve().read_bytes()) for p in folder.iterdir()}
            stage, info = ortgenai_mac.stage_folder(folder, overlay, "genai_config overlay")
            try:
                self.assertEqual(sorted(p.name for p in stage.iterdir()), sorted(contents))
                for p in stage.iterdir():
                    self.assertFalse(p.is_symlink(), p)
                    self.assertEqual(p.resolve().parent, stage.resolve())  # both weights files in one real dir
                for name in ("model.onnx", "model.onnx.data", "tokenizer.json"):
                    self.assertEqual((stage / name).read_bytes(), contents[name])
                    self.assertIn(info["files"][name]["method"].split(" ")[0], ("clonefile", "hardlink"))
                staged = json.loads((stage / "genai_config.json").read_text())
                self.assertEqual(staged, ortgenai_mac.deep_merge(CONFIG, overlay))
                self.assertEqual(ortgenai_mac.threads_conditions(staged), {
                    "threads": "intra_op_num_threads 16 (genai_config)", "intraOpThreads": 16, "threadsChosenBy": "model"})
                self.assertEqual(info["files"]["genai_config.json"]["method"], "written (overlay applied)")
            finally:
                import shutil
                shutil.rmtree(stage)
            after = {p.name: (p.resolve(), p.resolve().read_bytes()) for p in folder.iterdir()}
            self.assertEqual(before, after)  # the cache's links, targets and bytes are unchanged
            self.assertEqual(json.loads((folder / "genai_config.json").read_text()), CONFIG)
            self.assertEqual(ortgenai_mac.threads_conditions(CONFIG, 8), {
                "threads": "engine default", "intraOpThreads": 4, "threadsChosenBy": "engine"})

    def test_dry_run_prints_the_staged_config_diff_and_removes_the_copy(self):
        overlay = '{"search": {"past_present_share_buffer": false}}'
        with tempfile.TemporaryDirectory() as tmp:
            folder, _ = hf_like_folder(Path(tmp), external_data=False)
            out = subprocess.run(
                [sys.executable, str(Path(ortgenai_mac.__file__)), "--model-id", "onnx-community/Qwen3-0.6B-ONNX",
                 "--model-dir", str(folder), "--backend", "cpu", "--runs", "3", "--dry-run", "--overlay", overlay],
                capture_output=True, text=True, env=dict(os.environ, HF_HUB_OFFLINE="1"))
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('-        "past_present_share_buffer": true,', out.stdout)
            self.assertIn('+        "past_present_share_buffer": false,', out.stdout)
            self.assertIn("staged copy removed: True", out.stdout)
            self.assertIn("past_present_share_buffer False", out.stdout)
            bad = subprocess.run(
                [sys.executable, str(Path(ortgenai_mac.__file__)), "--model-id", "x/y", "--model-dir", str(folder),
                 "--backend", "cpu", "--dry-run", "--overlay", "[1]"], capture_output=True, text=True)
            self.assertEqual(bad.returncode, 2)
            self.assertIn("--overlay must be a non-empty JSON object", bad.stderr)


class HostTests(unittest.TestCase):
    def test_the_command_is_as_it_ran_without_the_label_of_the_lock(self):
        for words, want in ((["python3", "x.py", "--quiet-label", "list-a", "--runs", "3"], "python3 x.py --quiet-label ... --runs 3"),
                            (["python3", "x.py", "--quiet-label=list a", "--campaign-note", "a b"], "python3 x.py --quiet-label=... --campaign-note 'a b'"),
                            (["python3", "x.py", "--runs", "3"], "python3 x.py --runs 3")):
            self.assertEqual(ortgenai_mac.harness_command(words), want)

    def test_the_record_says_whether_the_lock_is_held_not_what_it_says(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(ortgenai_mac, "QUIET_LOCK", Path(temp) / "lock"), \
                patch.object(ortgenai_mac, "process_info", lambda: ("nominal", False)), \
                patch("subprocess.run", lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, "", "")):
            for text, label, want in ((None, "list-a", (False, False)), ("list-a timing pid 7", "list-a", (True, True)), ("list-b timing pid 7", "list-a", (True, False)),
                                      ("list-b timing pid 7", "", (True, False))):
                if text:
                    ortgenai_mac.QUIET_LOCK.write_text(text)
                host = ortgenai_mac.host_snapshot(quiet_label=label)
                self.assertEqual((host["snapshot"]["quietWindow"], host["snapshot"]["hostQuiet"]), want)
                self.assertNotIn("timing pid", json.dumps(host))


if __name__ == "__main__":
    unittest.main()
