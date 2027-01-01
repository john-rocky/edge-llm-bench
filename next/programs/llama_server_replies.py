"""Ask a llama-server one question several times in one start and print each reply as it comes.

    python3 llama_server_replies.py SERVER --prompt-file FILE --tokens N --replies N [--rest SECONDS] [--thinking true|false] WORDS FOR THE SERVER

Every reply stands behind a line "<<< reply N >>>", and one line of JSON behind it holds what the server says of it: prompt_tokens,
reply_tokens, prefill_tps, decode_tps, ttft_ms. Outside the server we time the first and last text and the end of the stream.
The server's own log goes to standard error when the server has ended.

No question finds anything of an earlier one: the server gets one slot and no prompt cache, each request says cache_prompt false,
and a reply for which the server took a token from a cache ends this program with an error."""
import argparse
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path

VERSION = 1
ALONE = ["--host", "127.0.0.1", "--offline", "-np", "1", "--no-cache-prompt", "--cache-ram", "0", "--ctx-checkpoints", "0",
         "--no-context-shift", "--jinja", "--reasoning-format", "none"]


def say(text):
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    sys.stdout.buffer.flush()


def ready(server, port, deadline):
    """Wait until the file is loaded."""
    while server.poll() is None and time.monotonic() < deadline:
        try:
            one = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            one.request("GET", "/health")
            if one.getresponse().status == 200:
                return
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.02)
    raise SystemExit(f"llama-server did not get ready, exit code {server.poll()}")


def native_body(port, count, tokens):
    ids = [1] * count
    if sys.platform == "darwin":
        # Match the Mac app's seed-zero sequence over the model's vocabulary.
        link = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        link.request("GET", "/v1/models")
        try:
            vocab = json.load(link.getresponse())["data"][0]["meta"]["n_vocab"]
            if type(vocab) is not int or vocab < 1: raise ValueError
        except (LookupError, TypeError, ValueError):
            raise SystemExit("llama-server did not give the vocabulary size.") from None
        finally:
            link.close()
        mask = (1 << 64) - 1
        for i in range(count):
            z = ((i + 2) * 0x9E3779B97F4A7C15) & mask
            z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & mask
            z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & mask
            ids[i] = (z ^ (z >> 31)) % vocab
    return dict(prompt=ids, n_predict=tokens, temperature=0, ignore_eos=True, cache_prompt=False, stream=False)


def ask(port, body, limit):
    """Print one reply while it comes. Gives the server's timings and our own."""
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=limit)
    question = json.dumps(body)
    texts = pieces = 0
    asked = time.monotonic()
    native = "n_predict" in body
    link.request("POST", "/completion" if native else "/v1/chat/completions", question, {"Content-Type": "application/json"})
    answer, timings = link.getresponse(), None
    if answer.status != 200:
        raise SystemExit(f"llama-server refused the question: {answer.status} {answer.read()[:300]!r}")
    if native:
        timings = json.load(answer)["timings"]
        return timings, dict(end_ms=1000 * (time.monotonic() - asked))
    for line in answer:
        if not line.startswith(b"data: "):
            continue
        if line.strip() == b"data: [DONE]":
            ended = time.monotonic() - asked
            break
        piece = json.loads(line[6:])
        timings = piece.get("timings") or timings
        for choice in piece.get("choices", []):
            text = choice.get("delta", {}).get("content")
            if text or texts: pieces += 1       # one without text between two others is a step of the engine too
            if text:
                last_text = time.monotonic() - asked
                if not texts: first_text = last_text
                texts = pieces
                say(text)
    else:
        raise SystemExit("llama-server stream ended before [DONE].")
    if not timings:
        raise SystemExit("llama-server gave no timings")
    outside = dict(first_text_ms=1000 * first_text, last_text_ms=1000 * last_text, texts=texts, end_ms=1000 * ended) if texts else None
    return timings, outside


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("server")
    prompt = parser.add_mutually_exclusive_group(required=True)
    prompt.add_argument("--prompt-file")
    prompt.add_argument("--prompt-tokens", type=int)
    parser.add_argument("--tokens", type=int, default=128)
    parser.add_argument("--replies", type=int, default=1)
    parser.add_argument("--rest", type=float, default=0)
    parser.add_argument("--thinking", choices=("true", "false"))
    parser.add_argument("--limit", type=float, default=600, help="seconds for loading and for each reply")
    a, words = parser.parse_known_args()       # every other word is the server's, wherever it stands
    question = None
    if a.prompt_file:
        with open(a.prompt_file, encoding="utf-8", newline="") as file:
            question = file.read()
    body = {"messages": [{"role": "user", "content": question}], "max_tokens": a.tokens, "temperature": 0, "cache_prompt": False, "stream": True}
    if a.thinking:
        body["chat_template_kwargs"] = {"enable_thinking": a.thinking == "true"}
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    report = os.environ.pop("BENCH_SERVER_MEMORY", None)
    if report:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from places import high_power, monitor
    with tempfile.TemporaryFile() as log:
        server = subprocess.Popen([a.server, *ALONE, "--port", str(port), *words], stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        try:
            note = high_power(server) if report else None
            with monitor(server) if report else nullcontext() as readings:
                ready(server, port, time.monotonic() + a.limit)
                if a.prompt_tokens:
                    body = native_body(port, a.prompt_tokens, a.tokens)
                for n in range(1, a.replies + 1):
                    if n > 1 and a.rest: time.sleep(a.rest)
                    say(f"<<< reply {n} >>>\n")
                    try:
                        t, outside = ask(port, body, a.limit)
                    except (http.client.IncompleteRead, ConnectionError, json.JSONDecodeError) as error:
                        raise SystemExit(f"llama-server reply was interrupted ({type(error).__name__}).") from None
                    if t.get("cache_n"):
                        raise SystemExit(f"llama-server took {t['cache_n']} tokens of reply {n} from a cache")
                    info = dict(prompt_tokens=t["prompt_n"], reply_tokens=t["predicted_n"], prefill_tps=t["prompt_per_second"],
                                decode_tps=t["predicted_per_second"], ttft_ms=t["prompt_ms"])
                    if outside:
                        info["outside"] = outside
                    say("\n" + json.dumps(info) + "\n")
            if report:
                with open(report, "x", encoding="utf-8") as file: json.dump([readings, note], file)
        finally:
            code = server.poll()
            if code is None:
                server.terminate()
                try:
                    server.wait(10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
            log.seek(0)
            sys.stderr.buffer.write(re.sub(rb"127\.0\.0\.1:\d+", b"127.0.0.1", log.read()))
        if code is not None:
            raise SystemExit(f"llama-server exited on its own with code {code}.")


if __name__ == "__main__":
    main()
