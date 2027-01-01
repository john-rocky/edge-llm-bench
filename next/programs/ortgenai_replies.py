"""One model load, a fresh greedy GenAI generator for each copy of the task.

The Python API gives us tokens, not benchmark statistics. Time the calls at
the first pick and each later step. The parent samples process memory.
"""
import argparse
from contextlib import contextmanager, redirect_stdout
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

DEVICES = {"cpu": "CPU", "webgpu": "WebGPU", "cuda": "CUDA", "dml": "DirectML"}


def say(text):
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    sys.stdout.buffer.flush()


@contextmanager
def local_weights(folder):
    """ORT rejects external data linked outside the model folder in Hub snapshots."""
    files = [p for p in folder.rglob("*") if p.is_file()]
    weights = [p for p in files if p.suffix not in (".json", ".jinja", ".txt", ".model", ".md")]
    if len(weights) < 2 or not any(p.is_symlink() for p in weights):
        yield folder
        return
    with tempfile.TemporaryDirectory() as stage:
        for path in files:
            target = Path(stage) / path.relative_to(folder)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(path.resolve(), target)
            except OSError:
                shutil.copyfile(path, target)
        yield Path(stage)


def reply(og, model, tokenizer, messages, eos, context, budget):
    asked = time.perf_counter()
    prompt = tokenizer.apply_chat_template(messages, add_generation_prompt=True)
    ids = tokenizer.encode(prompt)
    if len(ids) + budget > context:
        raise ValueError(f"{len(ids)} prompt tokens plus {budget} reply tokens exceed context {context}")
    stream = tokenizer.create_stream()
    params = og.GeneratorParams(model)
    params.set_search_options(max_length=context, do_sample=False)
    generator = og.Generator(model, params)
    start = time.perf_counter()
    generator.append_tokens(ids)
    count, later, first_text = 0, 0., None
    while count < budget and not generator.is_done():
        before = time.perf_counter()
        generator.generate_next_token()
        token = int(generator.get_next_tokens()[0])
        now = time.perf_counter()
        count += 1
        if count == 1:
            first = now
        else:
            later += now - before
        if token in eos:
            break
        piece = stream.decode(token)
        if piece:
            last_text = 1000 * (time.perf_counter() - asked)
            if first_text is None:
                first_text, first_piece = last_text, count
            last_piece = count
            say(piece)
    ended = 1000 * (time.perf_counter() - asked)
    if not count:
        raise RuntimeError("GenAI returned no tokens")
    info = dict(prompt_tokens=len(ids), reply_tokens=count, context_tokens=context,
                prefill_tps=len(ids) / (first - start) if first > start else None,
                decode_tps=(count - 1) / later if later else None,
                ttft_ms=1000 * (first - asked), total_ms=ended)
    if first_text is not None:
        info["outside"] = dict(first_text_ms=first_text, last_text_ms=last_text,
                               texts=last_piece - first_piece + 1, end_ms=ended)
    say("\n" + json.dumps(info) + "\n")


def run(folder, args):
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    if args.provider == "cuda":
        # NVIDIA's libraries lie in packages of their own. What this says is no part of a reply.
        import onnxruntime
        with redirect_stdout(sys.stderr):
            onnxruntime.preload_dlls()
    import onnxruntime_genai as og

    if hasattr(og, "disable_telemetry_events"):
        og.disable_telemetry_events()
    if args.provider == "webgpu":
        import onnxruntime_ep_webgpu as ep
        og.register_execution_provider_library(ep.get_ep_name(), ep.get_library_path())
    config = og.Config(str(folder))
    published = json.loads((folder / "genai_config.json").read_bytes())["model"]
    options = published.get("decoder", {}).get("session_options", {}).get("provider_options", [])
    # An empty provider list runs on CPU. Keep the publisher's options when the provider already fits.
    if [name for p in options for name in p] != [args.provider] and (options or args.provider != "cpu"):
        config.clear_providers()
        if args.provider != "cpu":
            config.append_provider(args.provider)
    model = og.Model(config)
    print(f"[harness] model.device_type = {model.device_type}", file=sys.stderr, flush=True)
    if model.device_type != DEVICES[args.provider]:
        raise RuntimeError(f"Expected {DEVICES[args.provider]}, got {model.device_type}")
    tokenizer = og.Tokenizer(model)
    eos = published["eos_token_id"]
    with args.prompt_file.open(encoding="utf-8", newline="") as prompt:
        messages = json.dumps([{"role": "user", "content": prompt.read()}])
    for n in range(1, args.replies + 1):
        if n > 1 and args.rest: time.sleep(args.rest)
        say(f"<<< reply {n} >>>\n")
        reply(og, model, tokenizer, messages, eos if isinstance(eos, list) else [eos], args.context, args.tokens)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--provider", choices=DEVICES, required=True)
    parser.add_argument("--prompt-file", type=Path, required=True)
    parser.add_argument("--context", type=int, default=2048)
    parser.add_argument("--tokens", type=int, required=True)
    parser.add_argument("--replies", type=int, default=1)
    parser.add_argument("--rest", type=float, default=0)
    args = parser.parse_args()
    with local_weights(args.folder) as folder:
        run(folder, args)


if __name__ == "__main__":
    main()
