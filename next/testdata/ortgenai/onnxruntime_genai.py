"""Small stand-in for the calls in scripts/ortgenai_mac.py, like scripts/test_ortgenai_mac.py."""
import json
import os
from pathlib import Path
import time

assert os.environ["ORT_DISABLE_TELEMETRY"] == "1"
clock = 0.
time.perf_counter = lambda: clock
disabled = registered = False


def disable_telemetry_events():
    global disabled
    disabled = True


def register_execution_provider_library(name, path):
    global registered
    assert (name, path) == ("webgpu", "plugin")
    registered = True


class Config:
    def __init__(self, path):
        folder = Path(path)
        assert not (folder / "model.onnx.data").is_symlink()
        model = json.loads((folder / "genai_config.json").read_bytes())["model"]
        options = model.get("decoder", {}).get("session_options", {}).get("provider_options", [])
        self.provider = next((name for p in options for name in p), "cpu")

    def clear_providers(self):
        assert not os.getenv("KEEP_OPTIONS")
        self.provider = None

    def append_provider(self, name):
        assert self.provider is None
        assert name != "webgpu" or registered
        self.provider = name


class Model:
    def __init__(self, config):
        global clock
        assert disabled and not clock
        clock += 5
        self.device_type = os.getenv("FAKE_DEVICE") or {
            "cpu": "CPU", "cuda": "CUDA", "dml": "DirectML", "webgpu": "WebGPU"}[config.provider or "cpu"]


class Tokenizer:
    def __init__(self, model):
        pass

    def apply_chat_template(self, messages, add_generation_prompt):
        global clock
        assert add_generation_prompt
        assert json.loads(messages) == [{"role": "user", "content": os.environ["QUESTION"]}]
        clock += .125
        return "<|im_start|>user\n" + os.environ["QUESTION"] + "<|im_end|>\n<|im_start|>assistant\n"

    def encode(self, text):
        assert text.endswith("<|im_start|>assistant\n")
        return [7] * 19

    def create_stream(self):
        return self

    def decode(self, token):
        return ["", "", "On-device", " AI\n", "café", "<eos>"][token]


class GeneratorParams:
    def __init__(self, model):
        pass

    def set_search_options(self, **options):
        assert options == {"do_sample": False, "max_length": 2048}


class Generator:
    def __init__(self, model, params):
        global clock
        clock += .125
        self.n = 0

    def append_tokens(self, ids):
        global clock
        assert self.n == 0 and ids == [7] * 19
        clock += .375

    def generate_next_token(self):
        global clock
        clock += .125 if not self.n else .0625
        self.n += 1

    def get_next_tokens(self):
        return [self.n]

    def is_done(self):
        return self.n == 5
