#!/usr/bin/env python3
"""Check the Qwen4 Mac yardstick's greedy token IDs on one cached Hub revision."""
import argparse
import json
import os
from importlib import metadata
from pathlib import Path
import re
import subprocess
import tempfile

MODEL = "mlx-community/Qwen4-35B-A3B-4bit-text"
TAG = "qwen4-side-20261209"
PYTHON_REVISION = "9e1accb772d078c8702a5173b0ba4dfc3d50d030"
MAX_TOKENS = 32
PROMPTS = (
    "Explain what on-device AI means in simple terms.",
    "What is 7 + 5? Answer with one number.",
    "Complete this sequence: 2, 4, 6,",
)


def compare(label, actual, expected):
    if actual == expected:
        return True
    index = next((i for i, pair in enumerate(zip(actual, expected)) if pair[0] != pair[1]),
                 min(len(actual), len(expected)))
    left = actual[index] if index < len(actual) else "<end>"
    right = expected[index] if index < len(expected) else "<end>"
    print(f"  {label} first differs at index {index} (zero-based): yardstick={left} python={right}")
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("yardstick", type=Path)
    parser.add_argument("revision", help="Full 40-character model commit in the Hub cache")
    parser.add_argument("--hub-cache", type=Path, help="Directory containing models--mlx-community--...")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("Pass the full model revision")
    binary = args.yardstick.resolve(strict=True)
    version = subprocess.check_output([binary, "version"], text=True).splitlines()
    if f"engine-build={TAG}" not in version:
        parser.error(f"The executable must declare engine-build={TAG}")
    direct = metadata.distribution("mlx-lm").read_text("direct_url.json")
    if not direct or json.loads(direct).get("vcs_info", {}).get("commit_id") != PYTHON_REVISION:
        parser.error(f"Install mlx-lm from Git at {PYTHON_REVISION}")
    if metadata.version("mlx") != "0.32.4":
        parser.error("Install mlx==0.32.4 for this reference")
    from huggingface_hub.constants import HF_HUB_CACHE
    cache = args.hub_cache or Path(HF_HUB_CACHE)
    snapshot = (cache / ("models--" + MODEL.replace("/", "--")) / "snapshots" / args.revision).resolve(strict=True)
    index = json.loads((snapshot / "model.safetensors.index.json").read_text())
    for name in {"config.json", "generation_config.json", "chat_template.jinja", "tokenizer.json",
                 "tokenizer_config.json", *index["weight_map"].values()}:
        if not (snapshot / name).is_file():
            parser.error(f"Incomplete snapshot: missing {name}")
    print(f"{MODEL}@{args.revision}  {TAG}  mlx-lm@{PYTHON_REVISION}  temperature=0  max_tokens={MAX_TOKENS}",
          flush=True)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        staged = root / "mlx-swift" / MODEL.replace("/", "__")
        staged.parent.mkdir()
        staged.symlink_to(snapshot, target_is_directory=True)
        output = root / "ids.json"
        subprocess.run([binary, "mlx-answer-ids", output, str(MAX_TOKENS), *PROMPTS],
                       env=dict(os.environ, BENCH_MODELS_DIR=str(root)), check=True)
        answers = json.loads(output.read_text())

    if [row["prompt"] for row in answers] != list(PROMPTS):
        raise ValueError("Yardstick returned a different prompt set")

    # The Swift process has exited and released its weights before Python loads the snapshot.
    from mlx_lm import load, stream_generate
    from mlx_lm.sample_utils import make_sampler
    model, tokenizer = load(str(snapshot))
    ok = True
    for prompt, row in zip(PROMPTS, answers):
        input_ids = tokenizer.apply_chat_template([{"role": "user", "content": prompt}],
                                                  tokenize=True, add_generation_prompt=True)
        generated = [r.token for r in stream_generate(model, tokenizer, prompt=input_ids,
                                                       max_tokens=MAX_TOKENS, sampler=make_sampler(temp=0))]
        print(prompt)
        input_match = compare("chat template input", row["inputIDs"], input_ids)
        output_match = compare("generated IDs", row["generatedIDs"], generated)
        print(f"  generated IDs: {'MATCH' if output_match else 'DIFFER'} ({len(generated)} reference tokens)")
        ok &= input_match and output_match
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
