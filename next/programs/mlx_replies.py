"""Ask a model several times in one start of mlx-lm and print each reply as it comes.

    python3 mlx_replies.py FOLDER --prompt-file FILE --tokens N --replies N [--max-kv-size N] [--kv-bits N] [--draft-model FOLDER]
                           [--thinking true|false] [--rest SECONDS]
    python3 mlx_replies.py FOLDER --prompt-tokens N --tokens N --replies N

The Python is the one that the package lives in. Every reply stands behind a line "<<< reply N >>>", and one line of JSON behind it
holds what mlx-lm says of it: prompt_tokens, reply_tokens, prefill_tps, decode_tps, and ttft_ms, from the question to the first token.
Outside the engine we time the first and last text and the end of the stream.

No question finds anything of an earlier one: mlx-lm makes a new cache for each. The question goes through the chat template of the
model, and every token is the likeliest one, as "mlx_lm.generate --temp 0" writes it. A template that has no switch for a model's thoughts
drops the word about them, as it does in every other engine, and nothing is added here in its place."""
import argparse
import json
import sys
import time
from pathlib import Path

from mlx_lm import load, stream_generate


def say(text):
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    sys.stdout.buffer.flush()


def native(model, a):
    """Use the Swift benchmark's SplitMix64 sequence and count tokens without stopping at EOS."""
    import mlx.core as mx
    from mlx_lm.generate import generate_step

    config = json.loads((Path(a.folder) / "config.json").read_text(encoding="utf-8"))
    vocab = config.get("vocab_size") or config.get("text_config", {}).get("vocab_size")
    if type(vocab) is not int or vocab < 1:
        raise SystemExit("config.json has no vocabulary size.")
    mask = (1 << 64) - 1
    ids = []
    for i in range(a.prompt_tokens):
        z = ((i + 2) * 0x9E3779B97F4A7C15) & mask
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & mask
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & mask
        ids.append((z ^ (z >> 31)) % vocab)

    for n in range(1, a.replies + 1):
        say(f"<<< reply {n} >>>\n")
        began = time.perf_counter()
        count = 0
        for count, _ in enumerate(generate_step(mx.array(ids), model, max_tokens=a.tokens), 1):
            if count == 1: first = time.perf_counter()
        end = time.perf_counter()
        mx.synchronize()
        whole = time.perf_counter() - began
        if not count: raise SystemExit("mlx-lm gave no tokens.")
        info = dict(prompt_tokens=len(ids), reply_tokens=count, ttft_ms=1000 * (first - began),
                    prefill_tps=len(ids) / (first - began), outside=dict(end_ms=1000 * whole),
                    decode_tps=(count - 1) / (end - first) if count > 1 else None)
        say(json.dumps(info) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("folder")
    prompt = parser.add_mutually_exclusive_group(required=True)
    prompt.add_argument("--prompt-file")
    prompt.add_argument("--prompt-tokens", type=int)
    parser.add_argument("--tokens", type=int, default=128)
    parser.add_argument("--replies", type=int, default=1)
    parser.add_argument("--rest", type=float, default=0)
    parser.add_argument("--max-kv-size", type=int, help="tokens to keep room for")
    parser.add_argument("--kv-bits", type=int)
    parser.add_argument("--draft-model")
    parser.add_argument("--thinking", choices=("true", "false"))
    a = parser.parse_args()
    if a.prompt_tokens is not None:
        if a.prompt_tokens < 1 or a.tokens < 1: parser.error("Token counts must be positive.")
        return native(load(a.folder)[0], a)
    with open(a.prompt_file, encoding="utf-8", newline="") as file:
        question = [{"role": "user", "content": file.read()}]
    template = {} if a.thinking is None else {"enable_thinking": a.thinking == "true"}
    model, tokenizer = load(a.folder)
    options = {k: v for k, v in dict(max_kv_size=a.max_kv_size, kv_bits=a.kv_bits).items() if v is not None}
    if a.draft_model:
        options["draft_model"] = load(a.draft_model)[0]
    for n in range(1, a.replies + 1):
        if n > 1 and a.rest: time.sleep(a.rest)
        say(f"<<< reply {n} >>>\n")
        texts = pieces = 0
        asked, first = time.perf_counter(), None
        prompt = tokenizer.apply_chat_template(question, add_generation_prompt=True, **template)
        for piece in stream_generate(model, tokenizer, prompt, max_tokens=a.tokens, **options):
            now = time.perf_counter()
            if first is None: first = now        # the first token can have no text yet
            if piece.text or texts: pieces += 1     # one without text between two others is a step of the engine too
            if piece.text:
                last_text = now - asked
                if not texts: first_text = last_text
                texts = pieces
                say(piece.text)
        ended = time.perf_counter() - asked
        # mlx-lm divides all tokens by the time of the steps behind the first one.
        tokens = piece.generation_tokens
        info = dict(prompt_tokens=piece.prompt_tokens, reply_tokens=tokens, prefill_tps=piece.prompt_tps,
                    decode_tps=piece.generation_tps * (tokens - 1) / tokens if tokens > 1 else None, ttft_ms=1000 * (first - asked))
        if texts:
            info["outside"] = dict(first_text_ms=1000 * first_text, last_text_ms=1000 * last_text, texts=texts, end_ms=1000 * ended)
        say("\n" + json.dumps(info) + "\n")


if __name__ == "__main__":
    main()
