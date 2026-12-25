"""The rule for two engines that take turns on one computer, for each arm of compare.py that starts an engine several times:
which runs make a number, when one engine may be called faster, which answers take the speed away, and the sentences that
say so. Nothing here belongs to one platform.
"""
from collections import Counter, defaultdict, namedtuple
import datetime
import json
import re
import statistics

import answer_check
import compare_screen
import render_leaderboard
import stored_reply

STARTS = 3             # of each engine for a task (--quick: one)
RUNS, COUNTED = 4, (2, 3, 4)  # of the task in a start, and those that make its number (start_row)
NUMBER = "The number of a start is the median of its runs 2 to 4; the first run never counts."
ONE_START = (f"No order: too few starts. Each engine has 1, and an order needs {STARTS} of each that count: {STARTS - 1} more of each. Without --quick "
             f"each engine starts {STARTS} times.")
# Speeds this close are the same speed; answers this far apart in length are not the same work (no_order; prompts: prompts_unlike).
MEDIANS_APART, TOKENS_APART = 0.05, 0.10
REPLY_TOKENS = 32      # an engine whose reply is shorter is not called faster or slower (short_reply)
# How far a speed may be off the clock (check_clock): CLOCK_APART times, and CLOCK_SPARE seconds when the engine's times add up
# to more than the run took.
CLOCK_APART, CLOCK_SPARE = 1.5, 0.3
NO_CONTEXT = "LiteRT-LM's log does not say how long a context it made"  # it may be another one than the other engine's: no order


def in_turns(engines, number):
    """The engines in the order of round 1, 2, 3: A B, B A, A B."""
    return list(engines) if number % 2 else list(engines)[::-1]


# ---------------------------------------------------------------- the number of a start
def turn_rows(rows, rounds):
    """Keep the starts of a task together. The Mac uses the start number in its capture file name."""
    tasks = defaultdict(list)
    for row in rows:
        tasks[row.split()[3]].append(row)
    return [f"{row} start={number}" for group in tasks.values() for number in range(1, rounds + 1)
            for row in in_turns(group, number)]


def counted(rows):
    """The rows whose numbers count: arm_row's own choice, without a run that ended badly or a reply that failed."""
    return [row for row in rows if str(row.get("first_ever")) != "True" and not render_leaderboard.run_ended_flags(row)
            and not (row["text_check"] or "").startswith("FAIL")]


def start_row(runs):
    """The one place that makes a start's numbers: from {run: its row} to one row with the medians of the runs COUNTED."""
    rows = counted([runs[number] for number in COUNTED if number in runs])
    if len(rows) < len(COUNTED) or any((render_leaderboard.fnum(row[metric]) or 0) <= 0
                                       for row in rows for metric in ("prefill_tps", "decode_tps")):
        return None
    return dict(rows[0], **{name: str(statistics.median(float(row[name]) for row in rows))
                            for name in ("prefill_tps", "decode_tps", "ttft_ms") if all(row[name] for row in rows)})


class ClockApart(ValueError):
    """check_clock's refusal: the computer stood still, or the engine reads its clock wrongly."""


def check_clock(metrics, seconds):
    """ClockApart when a speed the engine reports does not fit the seconds its run took: it read its clock in another unit,
    say. The prompt and the answer are judged one by one, each by the time that the other one leaves. A run also has a
    template, a request and a last step: 0.1 s and a tenth of the other one leave room for them."""
    prompt = metrics["promptTokenCount"] / metrics["promptTokensPerSecond"]
    answer = metrics["generatedTokenCount"] / metrics["decodeTokensPerSecond"]
    if (any(seconds - other > CLOCK_APART * own + 0.1 + 0.1 * other for own, other in ((prompt, answer), (answer, prompt)))
            or prompt + answer > CLOCK_APART * seconds + CLOCK_SPARE):
        raise ClockApart(f"by its own speeds the engine took {prompt:.3f} s for the prompt and {answer:.3f} s for the answer, "
                         f"and the run took {seconds:.3f} s")


# ---------------------------------------------------------------- which engine is faster
# The starts of one row of a table that count, one row each. known: whether the computer was busy could be told. places: which
# start each one was, in the order all starts of the comparison ran
# name: what the words call it where the engine's name does not do (two files of one engine). launches: the runs of each of
# these starts, {number: row}.
Side = namedtuple("Side", "runtime runs gpu file known places name launches", defaults=("", ()))


# Under the sentences on who is faster, and under the tables.
TO_THE_FIRST_TOKEN = ("Reading is counted up to the first token of the answer. LiteRT-LM's own prefill speed stops one step before it, so the "
                      "two prefill speeds in the table divided give another ratio.")
WORDS = "In the tables, prefill is reading the prompt and decode is writing the answer."


NEAR = "too near each other"  # what render_leaderboard.order_words says when only the numbers stand against an order


def reading_named(lines):
    """Does one of these sentences rest on how fast the engines read the prompt? Its numbers are not the table's (TO_THE_FIRST_TOKEN)."""
    return any("reading the prompt" in line and ("no order" not in line or f": {NEAR} (" in line) for line in lines)


def side_name(side):
    return side.name or ("LiteRT-LM" if side.runtime.startswith("litert") else side.runtime)


def first_token_ms(side):
    """How long each run took from the start of the prompt to the first token of the answer. llama.cpp's prompt clock
    stops there. LiteRT-LM's stops one step earlier. The time to the first token it reports is an estimate: the time of the
    prompt and one average step of the answer. A shorter one is named where the engine counted that the token was there by then."""
    if side.runtime.startswith("litert"):
        return [min(float(row["ttft_ms"]), 1000 * float(row["prompt_tokens"]) / float(row["prefill_tps"]) + float(row.get("first_step_max_ms") or "inf"))
                for row in side.runs if float(row["ttft_ms"] or 0) > 0]
    return [1000 * float(row["prompt_tokens"]) / float(row["prefill_tps"]) for row in side.runs]


def speeds(side, reading):
    """The runs' tokens per second: of the prompt up to the first token of the answer, or of the answer."""
    if not reading:
        return [float(row["decode_tps"]) for row in side.runs]
    return [1000 * float(row["prompt_tokens"]) / ms for row, ms in zip(side.runs, first_token_ms(side))]


def start_places(starts):
    """{start: place in time order}, from {start: {run number: timestamp}}. A missing first run, unreadable clock
    or simultaneous starts leave the place unknown."""
    def began(times):
        try:
            read = {n: datetime.datetime.fromisoformat(str(t).replace("Z", "+00:00")) for n, t in times.items()}
        except ValueError:
            return None
        return read.get(1) if all(t.tzinfo for t in read.values()) else None

    times = {key: began(runs) for key, runs in starts.items()}
    counts = Counter(times.values())
    ordered = sorted(times, key=lambda key: (times[key] is None, times[key]))
    return {key: i if times[key] and counts[times[key]] == 1 else None for i, key in enumerate(ordered)}


def took_turns(one, other, sides=2):
    """Whether the starts that count ran in rounds, one of each side in every round, and not always the same one first. sides: of a round.
    Side by side with two of them; with three, the first and the last of a round have the other one between them."""
    if None in one.places or None in other.places:
        return False
    pairs = list(zip(sorted(one.places), sorted(other.places)))
    return all(0 < abs(a - b) < sides for a, b in pairs) and len({a < b for a, b in pairs}) == 2


def short_reply(name, tokens):
    """Why a reply of this many tokens gives no order, or None."""
    return f"a reply of {name} is only {tokens:.0f} tokens long" if tokens < REPLY_TOKENS else None


def run_speed(side, row, reading):
    """One run's tokens per second on the clock that the order reads (speeds). Where nobody timed LiteRT-LM's first token, its own prompt speed."""
    if reading and not float(row.get("ttft_ms") or 0):
        return float(row["prefill_tps"])
    return speeds(side._replace(runs=[row]), reading)[0]


def unsteady(one, other):
    """Why the numbers of two engines do not decide, or None: in every start of one of them the last run is far above the first
    one that counts, or far below it, and the last runs of the two do not say the same about who is ahead as their numbers."""
    def stands(speed, rival):     # 1 ahead, -1 behind, 0 about the same
        return (speed > rival * (1 + MEDIANS_APART)) - (rival > speed * (1 + MEDIANS_APART))

    def number(side, reading):
        return statistics.median(run_speed(side, row, reading) for row in side.runs)

    def last(side, reading):      # without the runs of its starts a side is as fast as its number
        return statistics.median([run_speed(side, runs[RUNS], reading) for runs in side.launches] or [number(side, reading)])

    for doing, reading in (("reading the prompt", True), ("writing the answer", False)):
        for side, rival in ((one, other), (other, one)):
            ends = [[run_speed(side, runs[run], reading) for run in (COUNTED[0], RUNS)] for runs in side.launches]
            for sign, word in ((1, "faster"), (-1, "slower")):
                if not ends or not all(sign * (end / first - 1) > MEDIANS_APART for first, end in ends):
                    continue
                now = stands(number(side, reading), number(rival, reading))
                if not now or now != stands(last(side, reading), last(rival, reading)):
                    return f"{side_name(side)} still gets {word} from run to run at {doing}, in each of its starts"
    return None


def no_order(one, other, computer="PC", sides=2):
    """Why neither engine may be called faster, whatever the numbers say; None when the numbers may. sides: took_turns."""
    if min(len(side.runs) for side in (one, other)) < STARTS:
        return compare_screen.too_few({side_name(side): len(side.runs) for side in (one, other)}, STARTS)
    if not took_turns(one, other, sides):
        return "the starts that count did not take turns"
    if not (one.known and other.known):
        return f"nobody could tell whether the {computer} was busy"
    for side in (one, other):
        if why := short_reply(compare_screen.called(side.runtime), min(float(row["gen_tokens"]) for row in side.runs)):
            return why
    for tokens, words in (("prompt_tokens", "prompts"), ("gen_tokens", "answers")):
        low, high = sorted(statistics.median(float(row[tokens]) for row in side.runs) for side in (one, other))
        if render_leaderboard.prompts_unlike(low, high) if words == "prompts" else high > low * (1 + TOKENS_APART):
            return f"their {words} are {low:.0f} and {high:.0f} tokens long"
    return unsteady(one, other)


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


def one_answer(texts):
    """Is every answer the same text, though the questions are not? An engine whose chat template leaves the question out does that."""
    return len(texts) > 1 and len({" ".join(text.split()) for text in texts}) == 1 and bool(texts[0].strip()) and not stored_reply.repeats(texts[0])


def wrong_answer(mine, cpu):
    """Why a row has no speed, however fast it was; None when its answers can be used. mine, cpu: {question: answer} of the
    row, and of the same file on the CPU when the row ran on a GPU. A small file can answer a question wrongly on every
    processor, and that says nothing of the engine: answer_check.usable decides, as for the model list. And what the file
    answers rightly on the CPU has to be right on the GPU too."""
    for question, answer in mine.items():
        if not answer["right"] and cpu.get(question, {}).get("right"):
            return f'the answer was wrong: {said(answer)} to "{question}" On the CPU this file says {said(cpu[question])}'
    if one_answer([answer["text"] for answer in mine.values()]):
        return (f"all {len(mine)} answers are the same: {said(next(iter(mine.values())))} The question did not reach the model. Check the chat "
                "template in the file.")
    if answer_check.usable({"answers": list(mine.values())}):
        return None
    for question, answer in mine.items():
        if answer_check.unreadable({}, answer, answer["expects"]):
            if answer["hit_the_limit"] and not stored_reply.repeats(answer["text"]):  # nobody saw its end
                return f'the answer was cut: it had not ended after {answer_check.LIMIT:,} tokens, to "{question}"'
            return f'the answer was wrong: {said(answer)} to "{question}"'
    for question, answer in mine.items():
        if not answer["right"]:
            return f'the answer was wrong: {said(answer)} to "{question}"'
    return f"it was asked {len(mine)} of the {len(answer_check.QUESTIONS)} short questions"


# ---------------------------------------------------------------- what the report says
def answer_starts(replies):
    """replies: {runtime: its reply to the text prompt}. The text check does not judge them, so a reader has to see them."""
    if replies:
        yield "How the answers to the text prompt start:"
    for runtime, text in replies.items():
        yield f"  {runtime}: {said({'text': text}, 100)}"


def missed(answers):
    """The questions of these answers that got a wrong one."""
    return [question for question, answer in answers.items() if not answer["right"]]


def answer_lines(kept, wrong, beside=lambda runtime, question: ""):
    """kept: answers_kept; wrong: {runtime: why its rows have no speed, or None}. beside: what else is known of a wrong answer."""
    if kept:
        yield "Right answers to four short questions: " + ", ".join(
            f"{runtime} {sum(answer['right'] for answer in answers.values())}" for runtime, answers in kept.items()) + "."
    for runtime, answers in kept.items():
        for question in [] if wrong[runtime] else missed(answers):
            yield (f'Wrong answer: {runtime} said {said(answers[question])} to "{question}" A small model can miss one, so the '
                   f"row keeps its speed.{beside(runtime, question)}")


def foot(rounds, what="engine"):
    """What the words of the tables mean, under them. what: the sides of the comparison are engines, or files."""
    if rounds < STARTS:
        return f"{WORDS}\nWarm: {NUMBER[0].lower()}{NUMBER[1:]}"
    return (f"{WORDS}\nWarm: each {what} started {STARTS} times for a task, the {what}s in turns. {NUMBER} The speeds are the medians "
            "of the starts.")


def not_counted(runtime, task, number, why, computer):
    return f"Not counted: {runtime}, {task}, start {number}. The {computer} was busy {why}."


def few(short, rows, told=True):
    """The rows with fewer starts that count than planned, in lines for the end of a report. short: [(its subject, how many count, how
    many were planned)]. rows: how many rows the tables have. told: do the lines under the tables name each start that does not count?"""
    if len(short) == rows > 1 and len({row[1:] for row in short}) == 1:
        short = [("every row", *short[0][1:])]
    lines = [f"For {subject}, {count} of the {planned} starts count{'s' if planned == 1 else ''}." for subject, count, planned in short]
    return lines[:-1] + [f"{line} The lines under the tables say why." for line in lines[-1:]] if told else lines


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
