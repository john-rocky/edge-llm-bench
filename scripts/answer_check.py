#!/usr/bin/env python3
"""Ask one model file a few short questions and keep the text: does it answer at all, before any speed is timed?

    python3 scripts/answer_check.py litert-lm PATH.litertlm --ref ORG/REPO/FILE --out results/answer-check/<date>
    python3 scripts/answer_check.py llama.cpp PATH.gguf     --ref ORG/REPO/FILE --out ... --llama-server PATH
    python3 scripts/answer_check.py mlx-swift FOLDER        --ref ORG/REPO      --out ...

It starts the runtime's own chat path (litert_lm's Python package, llama-server's chat endpoint, mlx-lm) with the
template stored in the file, greedy, thinking off where the template has the switch. A file passes when every answer
holds its expected word and none runs to the token limit. A model that thinks all the same is judged by what it says
after the thought. When the limit ended a reply and the other answers are right, the result is "cut", not "fail". The
record (questions, whole answers, engine version, file hash) is one JSON file; exit 1 without a pass. This is a
floor, not a quality score: it catches a broken file, a wrong template or an endless answer. The MLX files are checked
with mlx-lm (Python); the bench times them with mlx-swift-lm, whose own text check runs in every sitting.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import ctypes
import datetime
import hashlib
import importlib.metadata
import itertools
import json
import platform
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine_settings import settings  # noqa: E402
import model_bits  # noqa: E402
import stored_reply  # noqa: E402

QUESTIONS = (
    ("What is the capital of France? Answer in one short sentence.", r"\bparis\b"),
    ("What is 12 plus 30? Answer with the number only.", "42"),
    ("What day comes after Monday? Answer with one word.", r"\btuesday\b"),
    ("What is the chemical formula of water? Answer with the formula only.", r"\bh(2|₂)o\b"),
)
EXPECTED = "Paris", "42", "Tuesday", "H2O"  # the same four for a reader
# The four are what the unquantized (BF16) Qwen3-0.6B, the smallest model of the list, answers right out of a pool of ten:
# a wrong answer then points at the file, not at the size of the model.
LIMIT = 1024  # tokens of one reply, a thought included
# </think>, a model's own form of it such as </ifm|think> (K2-Horizon), or the marks between Muse Glimmer's thought and its answer
THOUGHT_END = r"</(?:[A-Za-z0-9_]+\|)?think>|<\|eom\|><\|start\|>assistant to=user<\|message\|>"
# Inkling writes its message marks out as text, and its card tells an app to remove them. Only these: any other mark in an
# answer may be a wrong chat template, and stays.
MARKS = re.compile(r"<\|(?:message_model|content_text|end_message)\|>")
# On Linux an MLX folder is read by mlx-lm, while the bench runs it with mlx-swift. A folder mlx-lm cannot load was not
# asked anything: no verdict on the file.
NOT_LOADED = re.compile(r"ValueError: (?:Model type \S+ not supported|The model at .* requires importing and running a custom|"
                        r"Received \d+ parameters not in model: \s*language_model\.)"
                        r"|UnknownNameError: \S+ is not built in, and no plug-in gives it in mlx_lm\.models\b")    # mlx-lm after 0.32.2


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 22):
            h.update(chunk)
    return h.hexdigest()


def content_key(path: Path, runtime: str = "") -> str:
    """The key models/file-bits.json uses; a Core AI source bundle (runtime "core-ai") is keyed by every file in it,
    by its path inside the bundle."""
    if runtime == "core-ai":
        return model_bits.content_key({f.relative_to(path).as_posix(): sha256(f) for f in path.rglob("*") if f.is_file()})
    if path.is_dir():
        files = sorted(path.glob("*.safetensors")) + [path / n for n in model_bits.MLX_SIDE_FILES if (path / n).exists()]
    else:
        files = [path.parent / n for n in model_bits.shard_names(path.name, [p.name for p in path.parent.iterdir()])]
    return model_bits.content_key({f.name: sha256(f) for f in files})


def reply_tokens(chat, phase="decode") -> int:
    """How many tokens LiteRT-LM read or wrote in the first turn, a hidden thought included."""
    from litert_lm import _ffi
    info = _ffi.create_checked(chat._lib, "litert_lm_conversation_get_benchmark_info", chat._ptr)
    try:
        return _ffi.get_checked(chat._lib, f"litert_lm_benchmark_info_get_{phase}_token_count_at", ctypes.c_size_t, info, 0)
    finally:
        chat._lib.litert_lm_benchmark_info_delete(info)


def litert_version(nightly=None):
    if nightly is None:
        return "litert-lm " + importlib.metadata.version("litert-lm-api")
    try:
        importlib.metadata.version("litert-lm-api")
    except importlib.metadata.PackageNotFoundError:
        pass
    else:
        raise ValueError("the release package is installed in the nightly environment")
    actual = importlib.metadata.version("litert-lm-api-nightly")
    if actual != nightly:
        raise ValueError("the installed LiteRT-LM nightly does not match --nightly")
    return "litert-lm-api-nightly " + actual


def ask_litert(path: Path, a, questions=QUESTIONS, limit=LIMIT, context=2048, receive=None) -> tuple[str, list[dict]]:
    import litert_lm
    plan = settings("package", litert_lm, a.backend, context, api="check")
    a.conditions = {"engineSettings": plan.record}
    out = []
    # the engine's benchmark switch makes it count the tokens of a reply; its finish reason is "stop" at the limit too
    with litert_lm.Engine(str(path), **plan.options) as engine:
        for q, _ in questions:
            turn = settings("conversation", litert_lm, limit, "check")
            plan.record.update(turn.record)
            with engine.create_conversation(**turn.options) as c:
                text = thought = ""
                began = time.monotonic()
                for part in c.send_message_stream(q, **turn.send):
                    text += "".join(x.get("text", "") for x in part.get("content", []) if x.get("type") == "text")
                    thought += "".join((part.get("channels") or {}).values())  # a thought the engine keeps out of the text
                seconds = time.monotonic() - began
                tokens = reply_tokens(c)
                full = tokens >= limit
                if context <= limit:
                    full |= tokens + reply_tokens(c, "prefill") >= context - 1
                out.append({"text": text, "full": full, "tokens": tokens, "seconds": round(seconds, 3),
                            **({"thought": thought} if thought else {})})
                if receive:
                    receive(out[-1])
    return litert_version(getattr(a, "nightly", None)), out


def llama_version(server):
    version = subprocess.run([server, "--version"], capture_output=True, text=True, errors="replace")
    return next((x for x in (version.stdout + version.stderr).splitlines() if x.startswith("version")), "unknown")


def several(questions, start, finished, together):
    """Keep several questions running and give the replies out in the order of the questions. start(n, question) begins one;
    finished() waits for the program and returns [(n, reply or exception)] of those that ended."""
    questions, begun, running, ready, due, more = iter(questions), 0, 0, {}, 0, True
    while True:
        while more and running < together:
            question = next(questions, None)
            if question is None:
                more = False
            else:
                start(begun, question[0])
                begun, running = begun + 1, running + 1
        if not running:
            return
        for n, reply in finished():
            ready[n] = reply
            running -= 1
            if isinstance(reply, BaseException):
                more = False
        while due in ready:
            reply = ready.pop(due)
            if isinstance(reply, BaseException):
                raise reply
            yield reply
            due += 1


def ask_llama(path: Path, a, questions=QUESTIONS, limit=LIMIT, context=2048, receive=None) -> tuple[str, list[dict]]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    version = llama_version(a.llama_server)
    together = getattr(a, "together", 1)
    plan = settings("server", "check", str(path), "127.0.0.1", str(port), a.threads, context=context, gpu=a.backend == "gpu",
                    together=together)
    a.conditions = {"engineSettings": plan.record}
    pool = concurrent.futures.ThreadPoolExecutor(together)
    p = subprocess.Popen([a.llama_server, *plan.args],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(600):
            if p.poll() is not None:
                raise RuntimeError(f"llama-server ended with code {p.returncode} before it was ready")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                    if r.status == 200:
                        break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError("llama-server was not ready after 10 minutes")
        out = []

        def ask(q):
            request = settings("request", "check", q, limit)
            plan.record.update(request.record)
            body = request.options
            req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
            began = time.monotonic()
            with urllib.request.urlopen(req, timeout=1800 if together == 1 else 3600) as r:
                said = json.load(r)
            choice = said["choices"][0]
            message = choice.get("message")
            if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                raise ValueError("llama-server returned a message without text")
            return {"text": message["content"], "full": choice["finish_reason"] == "length",
                    "tokens": said["usage"]["completion_tokens"], "seconds": round(time.monotonic() - began, 3)}

        if together == 1:
            replies = (ask(q) for q, _ in questions)
        else:
            props, models = (json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/{page}", timeout=60)) for page in ("props", "v1/models"))
            rooms = props["total_slots"], props["default_generation_settings"]["n_ctx"]
            # alone or not, a question gets no more room than the model was trained with
            room = min(context, models["data"][0]["meta"]["n_ctx_train"])
            if rooms != (together, room):
                raise RuntimeError(f"llama-server has {rooms[0]} rooms of {rooms[1]} tokens, not {together} of {room}")
            running = {}

            def finished():
                done, _ = concurrent.futures.wait(running, return_when=concurrent.futures.FIRST_COMPLETED)
                ended = []
                for one in done:
                    error = one.exception()
                    ended.append((running.pop(one), one.result() if error is None else error))
                return ended

            replies = several(questions, lambda n, q: running.update({pool.submit(ask, q): n}), finished, together)
        for reply in replies:
            out.append(reply)
            if receive:
                receive(reply)
        return f"llama.cpp {version}", out
    finally:
        p.terminate()
        try:
            p.wait(30)
        except subprocess.TimeoutExpired:  # it may wait for the replies that it still writes
            p.kill()
            p.wait(30)
        pool.shutdown(cancel_futures=True)


# What the chat templates of Qwen3 write where the thought is switched off.
NO_THOUGHT = "<think>\n\n</think>\n\n"


def ask_mlx(path: Path, a, questions=QUESTIONS, limit=LIMIT, context=2048, receive=None) -> tuple[str, list[dict]]:
    """A chat template without a switch for the thought drops enable_thinking=False without a word, and the file thinks
    (Qwen/Qwen3-1.7B-MLX-4bit). There the question is asked again, and from then on the prompt ends with the closed empty thought.
    Of questions asked together the first one is begun alone, to see its first words."""
    if backend := getattr(a, "backend", None):
        import mlx.core as mx
        mx.set_default_device(getattr(mx, backend))
    from mlx_lm import load, stream_generate
    together = getattr(a, "together", 1)
    plan = settings("mlx", limit, trust=a.trust_remote_code, together=together)
    a.conditions = {"engineSettings": plan.record}
    model, tok = load(str(path), **plan.load)
    out, closed = [], None

    asked = lambda q: tok.apply_chat_template([{"role": "user", "content": q}], **plan.template)  # noqa: E731

    def written(q):
        return asked(q) if closed is None else asked(q) + closed

    parts = lambda q: stream_generate(model, tok, written(q), **plan.options)  # noqa: E731

    def thinks(text):
        """Whether the reply begins with a thought that no switch has stopped; the next prompts then close it."""
        nonlocal closed
        if not text.lstrip().startswith("<think>"):
            return False
        if closed is not None:
            return True  # several questions can already be in flight
        closed = tok.encode(NO_THOUGHT, add_special_tokens=False)
        print(f"{path.name}: the chat template has no switch for the thought; the prompt now ends with a closed empty one", file=sys.stderr)
        return True

    def ask(q):
        while True:
            text, reason = "", None
            for part in parts(q):
                text, reason = text + part.text, part.finish_reason
            if closed is not None or not thinks(text):
                return {"text": text, "full": reason == "length"}

    if together == 1:
        replies = (ask(q) for q, _ in questions)
    else:
        questions = iter(questions)
        for first in questions:
            text = ""
            for part in parts(first[0]):
                text += part.text
                if len(text.lstrip()) >= len("<think>"):
                    break
            thinks(text)
            questions = itertools.chain([first], questions)
            break
        from mlx_lm.generate import BatchGenerator
        batch = BatchGenerator(model, stop_tokens=[[t] for t in tok.eos_token_ids], **plan.batch)
        # The batch returns replies in question order. Keep the prompts for any that need asking again.
        questions, prompts = itertools.tee(questions)
        together_replies = mlx_together(batch, tok, written, questions, together)
        replies = (ask(q) if thinks(reply["text"]) else reply for reply, (q, _) in zip(together_replies, prompts))
    for reply in replies:
        out.append(reply)
        if receive:
            receive(reply)
    return "mlx-lm " + importlib.metadata.version("mlx-lm"), out


def mlx_together(batch, tok, written, questions, together):
    """The replies out of mlx-lm's own batch."""
    running = {}

    def start(n, q):
        one, = batch.insert([written(q)])
        running[one] = n, tok.detokenizer

    def finished():
        ended = []
        for part in batch.next_generated():
            if part.uid not in running:  # A failed reply can still generate tokens.
                continue
            n, text = running[part.uid]
            try:
                if part.finish_reason != "stop":
                    text.add_token(part.token)
                if part.finish_reason:
                    text.finalize()
                    ended.append((n, {"text": text.text, "full": part.finish_reason == "length"}))
                    del running[part.uid]
            except Exception as exc:
                del running[part.uid]
                ended.append((n, exc))
        return ended

    try:
        yield from several(questions, start, finished, together)
    finally:
        batch.close()


ASK = {"litert-lm": ask_litert, "llama.cpp": ask_llama, "mlx-swift": ask_mlx}


# the LaTeX spellings of the water formula that count as the formula itself (spaces removed; one subscript form each)
LATEX_WATER = {f"{w}" for h, o in (("H", "O"), ("\\text{H}", "\\text{O}"), ("\\mathrm{H}", "\\mathrm{O}"),
                                   ("\\rm{H}", "\\rm{O}")) for w in (f"{h}_2{o}", f"{h}_{{2}}{o}")} \
    | {f"{c}{{{w}}}" for c in ("\\text", "\\mathrm", "\\rm") for w in ("H_2O", "H_{2}O", "H2O")} \
    | {"H$_2$O", "H$_{2}$O"}
# the formula with the LaTeX subscript but without math delimiters, as Qwen3.5-0.8B writes it; not the start of H_2O_2
PLAIN_WATER = re.compile(r"\bH_(?:2|\{2\})O\b(?!\s*[_^])")


def unmarked(text: str) -> str:
    """The text without Inkling's message marks; a text that holds any other mark stays as written."""
    bare = MARKS.sub(" ", text)
    return text if bare == text or re.search(r"<\|\w+\|>", bare) else bare.strip()


def judge(text: str, want: str) -> bool:
    """The text after the last thought holds the expected word; a thought that never closed is no answer."""
    text = unmarked(text)
    answer = re.split(THOUGHT_END, text)[-1]
    if re.search(r"<(?:[A-Za-z0-9_]+\|)?think>", answer):
        return False
    if want == QUESTIONS[3][1]:
        # the formula written in LaTeX ($\text{H}_2\text{O}$): one pair of math delimiters, then one \boxed{} come off,
        # then spaces are dropped, and what is left must be one of the usual spellings of the formula, exactly
        s = answer.strip().rstrip(".").strip()
        for a, b in (("$$", "$$"), ("$", "$"), ("\\(", "\\)"), ("\\[", "\\]")):
            if len(s) > len(a) + len(b) and s.startswith(a) and s.endswith(b):
                s = s[len(a):-len(b)]
                break
        s = s.strip()
        if s.startswith("\\boxed{") and s.endswith("}"):
            s = s[len("\\boxed{"):-1]
        if s.replace(" ", "") in LATEX_WATER:
            return True
        if not re.search(r"\$|\\\(|\\\[", answer):  # H_2O outside LaTeX is read like H2O, in a sentence too
            answer = PLAIN_WATER.sub("H2O", answer)
    if not want.isdigit():
        return bool(re.search(want, answer, re.I))
    # a number: the answer ends with it, names no number but it and those of the question, and puts no sign on it
    plain = re.sub(r"[*`$\\\s]+", " ", re.sub(r"\\boxed\{([^{}]*)\}", r"\1", answer)).strip().rstrip(". ")
    return bool(re.search(rf"(?:^|[=:] ?|\b(?:is|equals) |\b{want}\.? ){want}$", plain, re.I)) \
        and set(re.findall(r"\d+(?:[.,/]\d+)*", plain)) <= {"12", "30", want}


def was_cut(record: dict, answer: dict, want: str) -> bool:
    """Did the token limit end this reply? The record says so, but for a LiteRT-LM record without a token count: until
    2026-12-23 every text of as many bytes as the limit has tokens was marked as cut there. Such a text is whole when it
    closed its thought and what follows is one short line that ends: a full sentence, or the expected word alone."""
    text = answer.get("text") or ""
    if record.get("runtime") != "litert-lm" or "tokens" in answer or len(text.encode()) < LIMIT:
        return answer.get("hit_the_limit") is not False
    said = re.split(THOUGHT_END, text)[1:]
    last = said[-1].strip() if said else ""
    return not last or "\n" in last or len(last.encode()) >= LIMIT \
        or not (re.search(r"[.!?]$", last) or re.fullmatch(want, last, re.I))


def thoughts(record: dict) -> int:
    """How many answers began with a thought although the check turns thinking off: some chat templates have no switch for it.
    A closing mark alone ends one too ("Monday, Tuesday</think>Tuesday"); an empty thought is none."""
    n = 0
    for x in record.get("answers") or []:
        before, *after = re.split(THOUGHT_END, x.get("text") or "")
        bare = re.sub(r"^\s*<(?:[A-Za-z0-9_]+\|)?think>", "", before)
        n += bool((x.get("thought") or "").strip() or ((after or bare != before) and bare.strip()))
    return n


def verdict(record: dict) -> str:
    """Recomputed from the stored texts, so a record cannot claim a pass its answers do not show. "cut": the limit ended at
    least one reply before the model was done, and every other answer is right. A reply that ran to the limit in a loop is
    a fail, as no limit would be enough for it."""
    got = record.get("answers") or []
    if record.get("runtime") == "mlx-swift" and not got and NOT_LOADED.match(record.get("error") or ""):
        return "not loaded"
    if record.get("error") or [x.get("question") for x in got] != [q for q, _ in QUESTIONS]:
        return "fail"
    results = set()
    for x, (_, want) in zip(got, QUESTIONS):
        text = x.get("text") or ""
        if was_cut(record, x, want):
            results.add("fail" if stored_reply.repeats((x.get("thought") or "") + text) else "cut")
        else:
            results.add("pass" if judge(text, want) else "fail")
    return next(word for word in ("fail", "cut", "pass") if word in results)


def right(record: dict) -> int:
    """How many of the questions the stored texts answer rightly."""
    return sum(judge(x.get("text") or "", want) for x, (_, want) in zip(record.get("answers") or [], QUESTIONS))


def wrong(record: dict) -> dict[str, tuple[str, str]]:
    """{question: (what was expected, what came)} of the answers that keep the record from a pass."""
    out = {}
    for x, (question, want), word in zip(record.get("answers") or [], QUESTIONS, EXPECTED):
        text = x.get("text") or ""
        if was_cut(record, x, want):
            out[question] = word, f"no end within {record.get('token_limit', LIMIT)} tokens"
        elif not judge(text, want):
            said = " ".join(re.split(THOUGHT_END, unmarked(text))[-1].split())
            out[question] = word, said[:80] + "..." * (len(said) > 80) or "nothing"
    return out


def unreadable(record: dict, answer: dict, want: str) -> bool:
    """Is what follows the thought no answer to read: cut by the limit, empty, a thought that never closed, or a loop?"""
    said = re.split(THOUGHT_END, unmarked(answer.get("text") or ""))[-1]
    return bool(was_cut(record, answer, want) or not said.strip() or re.search(r"<(?:[A-Za-z0-9_]+\|)?think>", said)
                or stored_reply.repeats(said))


def speed(record: dict) -> float | None:
    """Reply tokens a second over the questions, the reading of each question included; None for a record that kept no times. It is
    good for one thing: two files that one machine asked the same questions. The first question stays out, for some of what an engine
    does only once falls into it."""
    got = (record.get("answers") or [])[1:]
    seconds = sum(x.get("seconds") or 0 for x in got)
    return round(sum(x["tokens"] for x in got) / seconds, 1) if seconds and all("seconds" in x and "tokens" in x for x in got) else None


def usable(record: dict) -> bool:
    """A file whose answers can be read: every question was asked and got an answer that ends, holds no loop and is not empty,
    and at least half are right (a file that breaks its weights answers none). A small model's wrong answer is a fact about
    the file, told by right(), and no reason to leave the file out of a table."""
    got = record.get("answers") or []
    if record.get("error") or [x.get("question") for x in got] != [q for q, _ in QUESTIONS]:
        return False
    return not any(unreadable(record, x, want) for x, (_, want) in zip(got, QUESTIONS)) and 2 * right(record) >= len(QUESTIONS)


def this_computer() -> str:
    """The words that a record has for the computer. A Mac is named by its chip, for a reader learns nothing from "Darwin arm64"."""
    chip = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout.strip() if sys.platform == "darwin" else ""
    return chip or f"{platform.system()} {platform.machine()}"


def usual_processor(runtime: str) -> str:
    """Where a runtime runs unless it is told otherwise: mlx-lm on the GPU of a Mac."""
    return "gpu" if runtime == "mlx-swift" and sys.platform == "darwin" else "cpu"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.partition("\n\nIt starts")[0] + "\n\nWhole examples, with what to install: "
                                 "docs/model-list.md, \"Adding a model\". For all files of a model at once: ./bench track",
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runtime", choices=("litert-lm", "llama.cpp", "mlx-swift"))
    ap.add_argument("path", type=Path)
    ap.add_argument("--ref", required=True, help="the file's name in models/tracked-models.json: ORG/REPO[/FILE]")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--on", default=this_computer())
    ap.add_argument("--backend", choices=("cpu", "gpu"), help="default: cpu, but gpu for mlx-swift on a Mac")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--llama-server", default="llama-server")
    ap.add_argument("--trust-remote-code", action="store_true",
                    help="mlx-swift only: let mlx-lm import the folder's own model module; the record names each .py file "
                         "at the folder's top level with its sha256")
    a = ap.parse_args()
    a.backend = a.backend or usual_processor(a.runtime)
    if a.trust_remote_code and a.runtime != "mlx-swift":
        ap.error("--trust-remote-code is for mlx-swift folders only")
    ask = ASK[a.runtime]
    record = {"ref": a.ref, "runtime": a.runtime, "sha256": content_key(a.path, a.runtime), "on": a.on, "backend": a.backend,
              "date": datetime.date.today().isoformat(), "time": datetime.datetime.now().strftime("%H%M%S.%f"), "token_limit": LIMIT}
    if a.trust_remote_code:  # the folder's own code ran: name it, with its content, so the record says what was run
        record["remote_code"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(a.path.glob("*.py"))}
    try:
        record["engine"], answers = ask(a.path, a)
        record["answers"] = [{"question": q, "expects": want, "text": r["text"], "hit_the_limit": r["full"],
                              "right": judge(r["text"], want), **{k: r[k] for k in ("tokens", "seconds", "thought") if k in r},
                              **({"marks_removed": True} if unmarked(r["text"]) != r["text"] else {})}
                             for (q, want), r in zip(QUESTIONS, answers)]
    except Exception as e:  # a file that does not load is a result, kept like any other
        record["error"] = f"{type(e).__name__}: {e}"[:2000]
    if hasattr(a, "conditions"):
        record["conditions"] = a.conditions
    record["result"] = verdict(record)
    import model_list    # it reads this module
    record.update(model_list.not_judged(record))
    a.out.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{a.runtime}__{a.ref}__{a.backend}") + f"__{record['date']}T{record['time']}.json"
    with open(a.out / name, "x", encoding="utf-8") as out:  # a record is never replaced: the list points at it
        out.write(json.dumps(record, indent=1, ensure_ascii=False) + "\n")
    print(f"{record['result']} {a.ref} " + (record.get("error") or " | ".join(
        x["text"].strip().replace("\n", " ")[:60] for x in record["answers"])) + (f" ({record['note']})" if "note" in record else ""))
    return record["result"] != "pass"


if __name__ == "__main__":
    sys.exit(main())
