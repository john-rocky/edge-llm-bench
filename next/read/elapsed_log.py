"""Match each decoded reply to its own console clocks."""
import json
import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Optional

from ..measurements import exact, valid as positive
from .fields import DECODE, PREFILL, V
from .identity import mapping


RE_PREFILL_SPEED = re.compile(r'Prefill Speed: ([\d.]+) tokens/sec')


def amount(x):
    return exact(x) if positive(x) else None


def milliseconds(text):
    """The units of a duration in a LiteRT-LM console, including minutes followed by seconds."""
    from parsers import RE_DURATION_PART
    units = dict(h=3600000, m=60000, s=1000, ms=1, us=exact('0.001'), ns=exact('0.000001'))
    parts = RE_DURATION_PART.findall(text)
    if not parts or ''.join(n + u for n, u in parts) != text:
        raise ValueError('Invalid duration')
    return sum(exact(n) * units[u] for n, u in parts)


def stamp(line):
    from parsers import RE_GLOG_TIME
    match = RE_GLOG_TIME.match(line)
    return exact(match[1]) * 1000 if match else None


def agrees(printed, rate):
    """Allow half a unit at the last decimal place printed by the console."""
    if not printed or not rate:
        return False
    # Keep trailing zeroes. They say how closely the record must agree.
    places = len(printed.partition('.')[2])
    try:
        return abs(exact(printed) - exact(rate)) <= Fraction(1, 2 * 10 ** places)
    except ValueError:
        return False


@dataclass
class Turn:
    prompt: int
    reply: int
    opened: Fraction
    prompt_ms: Fraction
    reply_ms: Fraction
    limit: Optional[Fraction]
    step: Optional[Fraction]
    inside: Optional[Fraction]
    prefill_rate: str
    decode_rate: str
    all_prompts: int
    last_rate: str

    def matches(self, prompt, reply, raw):
        """An early importer added up the prompts of all turns and kept the speed of the last one. The reply follows the first."""
        speed = raw.get(PREFILL, {}).get(V)
        asked = (self.prompt == prompt and agrees(self.prefill_rate, speed)
                 or self.all_prompts == prompt and agrees(self.last_rate, speed))
        return self.reply == reply and asked and agrees(self.decode_rate, raw.get(DECODE, {}).get(V))


def turn(block, lines, mark, step):
    import parsers as log
    prompt, reply = log.RE_PREFILL_TIME.search(block), log.RE_DECODE_TIME.search(block)
    if not prompt or not reply:
        return None
    created, running = (next((stamp(s) for s in reversed(lines) if label in s), None)
                        for label in (log.LINE_CREATING, log.LINE_RUNNING))
    opened = running - created if created and running and running >= created else 0
    read, write = log.RE_PREFILL_TURN1.search(block), log.RE_DECODE_TURN1.search(block)
    if not read or not write:
        return None
    printed = stamp(mark[0])
    limit = None
    if printed and created and printed > created:
        limit = printed - created - sum(map(milliseconds, log.RE_LATER_PREFILL_TIME.findall(block)))
    return Turn(int(log.RE_PREFILL_TOKENS.search(prompt[0])[1]), int(log.RE_DECODE_TOKENS.search(reply[0])[1]),
                opened, milliseconds(prompt[1]), milliseconds(reply[1]), limit,
                amount(step.get('firstStepMS')), exact(step['firstStepInReplyMS']) if 'firstStepInReplyMS' in step else None,
                read[2], write[1], sum(map(int, log.RE_PREFILL_TOKENS.findall(block))), RE_PREFILL_SPEED.findall(block)[-1])


def turns(text):
    """Use the durations printed beside the rounded rates. A later prompt turn follows the reply."""
    import parsers as log
    text = log.cut_aggregated(text)
    marks = list(log.RE_BENCHMARK_INFO.finditer(text))
    steps = log.litert_first_steps(text)
    found, previous = [], 0
    for i, mark in enumerate(marks):
        lines = text[previous:mark.start()].splitlines()
        previous = mark.end()
        block = text[previous:marks[i+1].start() if i+1 < len(marks) else len(text)]
        try:
            found.append(turn(block, lines, mark, steps[i]))
        except ValueError:
            # A damaged block still occupies its own pass number.
            found.append(None)
    return found


def consoles(path):
    """A package logs a JSON line per call. The command line prints a BenchmarkInfo block."""
    try:
        text = Path(path).read_text(encoding='utf-8', errors='replace')
        marker = 'LITERTLM_RUN '
        runs = []
        for line in text.splitlines() if marker in text else ():
            if line.startswith(marker):
                try:
                    runs.append(mapping(json.loads(line[len(marker):])))
                except ValueError:
                    runs.append({})
        return runs or turns(text)
    except (ImportError, OSError, ValueError):
        return []


def package_limit(run, after, m):
    """The next prompt must fit before its first token."""
    first, following = (amount(r.get('init_to_first_token_time_in_second')) for r in (run, after))
    step = amount(m.get('firstStepAtMostMS'))
    prompt, next_prompt = (amount(r.get('last_prefill_token_count')) for r in (run, after))
    speed, next_speed = (amount(r.get('last_prefill_tokens_per_second')) for r in (run, after))
    if first and following and step and prompt and next_prompt and speed and next_speed:
        upper = 1000 * (following - next_prompt / next_speed - first + prompt / speed) + step
        return upper if upper > 0 else None
