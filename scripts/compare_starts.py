"""The rule for two engines that take turns on one computer, for each arm of compare.py that starts an engine several times:
which runs make a number, when one engine may be called faster, which answers take the speed away, and the sentences that
say so. Nothing here belongs to one platform.
"""
from collections import defaultdict, namedtuple
import json
import re
import statistics

import answer_check
import cell_gate
import render_leaderboard

STARTS = 3             # of each engine for a task (--quick: one)
RUNS, COUNTED = 4, (2, 3, 4)  # of the task in a start, and those that make its number (start_row)
NUMBER = "The number of a start is the median of its runs 2 to 4; the first run never counts."
ONE_START = f"One start of each engine, so this does not say who is faster. Without --quick each engine has {STARTS}."
# When one engine may be called faster (no_order, faster). Medians this close are the same speed, and so are first tokens
# this few milliseconds apart; prompts or answers this far apart in length are not the same work.
MEDIANS_APART, FIRST_TOKENS_APART_MS, TOKENS_APART = 0.05, 10, 0.10
REPLY_TOKENS = 32      # an engine whose reply is shorter is not called faster or slower (short_reply)
CLOCK_APART = 10       # a speed is refused when it is this many times off the clock (check_clock)
NO_CONTEXT = "LiteRT-LM's log does not say how long a context it made"  # it may be another one than the other engine's: no order
LOOP_RATIO = 0.5       # cell_gate.py's own limit for a text that repeats itself


def in_turns(engines, number):
    """The engines in the order of round 1, 2, 3: A B, B A, A B."""
    return list(engines) if number % 2 else list(engines)[::-1]


# ---------------------------------------------------------------- the number of a start
def counted(rows):
    """The rows whose numbers count: arm_row's own choice, without a run that ended badly or a reply that failed."""
    return [row for row in rows if not render_leaderboard.run_ended_flags(row)
            and not (row["text_check"] or "").startswith("FAIL")]


def start_row(runs):
    """The one place that makes a start's numbers: from {run: its row} to one row with the medians of the runs COUNTED."""
    rows = counted([runs[number] for number in COUNTED if number in runs])
    if len(rows) < len(COUNTED):
        return None
    return dict(rows[0], **{name: str(statistics.median(float(row[name]) for row in rows))
                            for name in ("prefill_tps", "decode_tps", "ttft_ms") if all(row[name] for row in rows)})


def check_clock(metrics, seconds):
    """ValueError when a speed the engine reports does not fit the seconds its run took: it read its clock in another unit,
    say. The prompt and the answer are judged one by one, each by the time that the other one leaves. A run also has a
    template, a request and a last step; the fixed part and the tenth of the other one leave room for them."""
    prompt = metrics["promptTokenCount"] / metrics["promptTokensPerSecond"]
    answer = metrics["generatedTokenCount"] / metrics["decodeTokensPerSecond"]
    for what, own, other in (("prompt", prompt, answer), ("answer", answer, prompt)):
        left = seconds - other
        if left > CLOCK_APART * own + 0.3 + 0.1 * other:
            raise ValueError(f"by its own speeds the engine took {own:.3f} s for the {what}, and the run of {seconds:.2f} s "
                             f"leaves {left:.2f} s for it")
    if prompt + answer > CLOCK_APART * seconds + 10:
        raise ValueError(f"by its own speeds the engine took {prompt + answer:.2f} s, and the run took {seconds:.2f} s")


# ---------------------------------------------------------------- which engine is faster
# The starts of one row of a table that count, one row each. known: whether the computer was busy could be told. places: which
# start each one was, in the order all starts of the comparison ran
Side = namedtuple("Side", "runtime runs gpu file known places")


def side_name(side):
    return "LiteRT-LM" if side.runtime.startswith("litert") else side.runtime


def first_token_ms(side):
    """How long each run took from the start of the prompt to the first token of the answer. llama.cpp's prompt clock
    stops there. LiteRT-LM's stops one step earlier. The time to the first token it reports is an estimate: the time of the
    prompt and one average step of the answer."""
    if side.runtime.startswith("litert"):
        return [float(row["ttft_ms"]) for row in side.runs if float(row["ttft_ms"] or 0) > 0]
    return [1000 * float(row["prompt_tokens"]) / float(row["prefill_tps"]) for row in side.runs]


def speeds(side, reading):
    """The runs' tokens per second: of the prompt up to the first token of the answer, or of the answer."""
    if not reading:
        return [float(row["decode_tps"]) for row in side.runs]
    return [1000 * float(row["prompt_tokens"]) / ms for row, ms in zip(side.runs, first_token_ms(side))]


def took_turns(one, other):
    """Whether the starts that count ran in pairs, one of each engine side by side, and not always the same one first."""
    pairs = list(zip(sorted(one.places), sorted(other.places)))
    return all(abs(a - b) == 1 for a, b in pairs) and len({a < b for a, b in pairs}) == 2


def short_reply(name, tokens):
    """Why a reply of this many tokens gives no order, or None."""
    return f"a reply of {name} is only {tokens:.0f} tokens long" if tokens < REPLY_TOKENS else None


def no_order(one, other, computer="PC"):
    """Why neither engine may be called faster, whatever the numbers say; None when the numbers may."""
    for side in (one, other):
        if len(side.runs) < STARTS:
            return f"{len(side.runs)} of the {STARTS} starts of {side_name(side)} count"
    if not took_turns(one, other):
        return "the starts that count did not take turns"
    if not (one.known and other.known):
        return f"nobody could tell whether the {computer} was busy"
    for side in (one, other):
        if why := short_reply(side_name(side), min(float(row["gen_tokens"]) for row in side.runs)):
            return why
    for tokens, words in (("prompt_tokens", "prompts"), ("gen_tokens", "answers")):
        low, high = sorted(statistics.median(float(row[tokens]) for row in side.runs) for side in (one, other))
        if high > low * (1 + TOKENS_APART):
            return f"their {words} are {low:.0f} and {high:.0f} tokens long"
    return None


def faster(one, other, reading):
    """The sentence that names the faster engine at reading the prompt or at writing the answer, or says that neither is.
    The slowest start of the faster one has to be above the fastest start of the slower one, and the medians more than
    MEDIANS_APART apart, two first tokens also more than FIRST_TOKENS_APART_MS."""
    doing = "reading the prompt" if reading else "writing the answer"
    found = [(side_name(side), speeds(side, reading)) for side in (one, other)]
    if any(len(read) < STARTS for _, read in found):
        return f"nobody can say which is faster at {doing}: a run has no time to the first token."
    (name, read), (slower, against) = sorted(found, key=lambda pair: -statistics.median(pair[1]))
    times = statistics.median(read) / statistics.median(against)
    if times <= 1 + MEDIANS_APART:
        return f"neither is faster at {doing}: they are within {MEDIANS_APART:.0%} of each other."
    if min(read) <= max(against):
        return (f"neither is faster at {doing}: their starts overlap ({name} {min(read):.0f} to {max(read):.0f}, "
                f"{slower} {min(against):.0f} to {max(against):.0f} tok/s).")
    if reading:
        first, second = (statistics.median(first_token_ms(side)) for side in (one, other))
        if abs(first - second) <= FIRST_TOKENS_APART_MS:
            return (f"neither is faster at {doing}: their first tokens come within {FIRST_TOKENS_APART_MS} ms of each "
                    "other.")
    return f"{name} is {times:.2f} times as fast as {slower} at {doing}."


# ---------------------------------------------------------------- the short questions of answer_check.py
def judged_answers(texts):
    """[(text, whether the limit cut it)] in the shape answer_check.py stores its answers."""
    if len(texts) != len(answer_check.QUESTIONS):
        raise ValueError(f"{len(texts)} answers to {len(answer_check.QUESTIONS)} questions")
    return [{"question": question, "expects": want, "text": text, "hit_the_limit": cut,
             "right": answer_check.judge(text, want)}
            for (question, want), (text, cut) in zip(answer_check.QUESTIONS, texts)]


def answers_kept(directory):
    """{runtime: its answers to the short questions, each judged from its text}."""
    kept = {}
    for path in sorted(directory.glob("*.answers.json")):
        answers = json.loads(path.read_text(encoding="utf-8"))["answers"]
        kept[path.name.removesuffix(".answers.json")] = {
            answer["question"]: dict(answer, right=answer_check.judge(answer["text"], answer["expects"]))
            for answer in answers}
    return kept


def said(answer, letters=60):
    """One answer for a line of the report."""
    text = " ".join(re.split(r"</(?:[A-Za-z0-9_]+\|)?think>", answer["text"])[-1].replace("|", "/").split())
    return f'"{text[:letters]}{"..." if len(text) > letters else ""}"'


def wrong_answer(mine, cpu):
    """Why a row has no speed, however fast it was; None when its answers can be used. mine, cpu: {question: answer} of the
    row, and of the same file on the CPU when the row ran on a GPU. A small file can answer a question wrongly on every
    processor, and that says nothing of the engine. So every answer has to end, without a loop, and two of the four have to
    be right. And what the file answers rightly on the CPU has to be right on the GPU too."""
    for question, answer in mine.items():
        if not answer["right"] and cpu.get(question, {}).get("right"):
            return f'the answer was wrong: {said(answer)} to "{question}" On the CPU this file says {said(cpu[question])}'
    few = 2 * sum(answer["right"] for answer in mine.values()) < len(mine)
    for question, answer in mine.items():
        if answer["hit_the_limit"] or not answer["text"].strip() or cell_gate.degenerate(answer["text"], LOOP_RATIO) or (
                few and not answer["right"]):
            return f'the answer was wrong: {said(answer)} to "{question}"'
    return None


# ---------------------------------------------------------------- what the report says
def answer_starts(replies):
    """replies: {runtime: its reply to the text prompt}. The text check does not judge them, so a reader has to see them."""
    if replies:
        yield "How the answers to the text prompt start:"
    for runtime, text in replies.items():
        yield f"  {runtime}: {said({'text': text}, 100)}"


def answer_lines(kept, wrong):
    """kept: answers_kept; wrong: {runtime: why its rows have no speed, or None}."""
    if kept:
        yield "Right answers to four short questions: " + ", ".join(
            f"{runtime} {sum(answer['right'] for answer in answers.values())}" for runtime, answers in kept.items()) + "."
    for runtime, answers in kept.items():
        for question, answer in answers.items():
            if not answer["right"] and not wrong[runtime]:
                yield (f'Wrong answer: {runtime} said {said(answer)} to "{question}" A small model can miss one, so the row '
                       "keeps its speed.")


def foot(rounds):
    """What "warm" means under the tables."""
    if rounds < STARTS:
        return f"Warm: {NUMBER[0].lower()}{NUMBER[1:]}"
    return (f"Warm: each engine started {STARTS} times for a task, the engines in turns. {NUMBER} The speeds are the medians "
            "of the starts.")


def not_counted(runtime, task, number, why, computer):
    return f"Not counted: {runtime}, {task}, start {number}. The {computer} was busy {why}."


def by_row(starts):
    """[(runtime, task, number)] in words, the starts of one row together."""
    rows = defaultdict(list)
    for runtime, task, number in starts:
        rows[runtime, task].append(str(number))
    return [f"{runtime}, {task}, start {', '.join(numbers)}" for (runtime, task), numbers in rows.items()]


def not_run(starts):
    """The starts that the time did not allow."""
    return [f"Not run, the time was up: {row}." for row in by_row(starts)]


def not_known(starts, computer):
    """The starts whose load nobody could read, before them or while they ran."""
    return [f"Not known: {row}. How busy the {computer} was could not be read, so this row has no order."
            for row in by_row(starts)]


def lacking(short, rows, busy):
    """The error a comparison ends with when a row has fewer starts that count than planned."""
    return (f"{short} of {rows} rows lack a start that counts; the report says why."
            f"{' Close other programs, then type the compare line again.' if busy else ''}")
