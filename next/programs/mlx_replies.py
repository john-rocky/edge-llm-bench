"""Ask a model several times in one start of mlx-lm and print each reply as it comes.

    python3 mlx_replies.py FOLDER --prompt-file FILE --tokens N --replies N [--max-kv-size N] [--kv-bits N] [--draft-model FOLDER]
                           [--thinking true|false] [--rest SECONDS]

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

from mlx_lm import load, stream_generate


def say(text):
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    sys.stdout.buffer.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("folder")
    parser.add_argument("--prompt-file", required=True)
    parser.add_argument("--tokens", type=int, default=128)
    parser.add_argument("--replies", type=int, default=1)
    parser.add_argument("--rest", type=float, default=0)
    parser.add_argument("--max-kv-size", type=int, help="tokens to keep room for")
    parser.add_argument("--kv-bits", type=int)
    parser.add_argument("--draft-model")
    parser.add_argument("--thinking", choices=("true", "false"))
    a = parser.parse_args()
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
