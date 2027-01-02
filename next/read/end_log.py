"""Find the return of one request or a limit on its duration in a runner's log."""
import json
import re
from dataclasses import dataclass
from fractions import Fraction
from math import isclose
from pathlib import Path
from typing import Optional

from ..measurements import exact, valid
from .elapsed_log import agrees, amount, package_limit
from .fields import DECODE, N, PREFILL, PROMPT, REPLY, V, VALUES
from .identity import mapping


@dataclass(frozen=True)
class Evidence:
    end: Optional[Fraction] = None
    limit: Optional[Fraction] = None
    room: Fraction = Fraction(0)
    durations: Optional[Fraction] = None


def pass_index(meta, c, p):
    """The measured iteration can differ from the number of the launch."""
    if meta['embedded']:
        return p[N]
    for source, keys in ((mapping(c.get('nativeBenchmark')), ('measuredIteration',)),
                         (c, ('passNumber', 'pass', 'iterationIndex', 'run', 'runIndex'))):
        for key in keys:
            if key in source:
                return source[key] if type(source[key]) is int and source[key] > 0 else 0
    return None


def rates(p):
    return [p[VALUES].get(k, {}).get(V) for k in (PREFILL, DECODE)]


def same_counts(p, prompt, reply):
    return (all(type(n) is int and n > 0 for n in (prompt, reply))
            and (prompt, reply) == (p[PROMPT], p[REPLY]))


def matches(p, prompt, reply, read, write):
    """Use the original counts and rates, before the table changes the first step."""
    if not same_counts(p, prompt, reply):
        return False
    return all(valid(got) and (own is None or isclose(got, own))
               for got, own in zip((read, write), rates(p)))


def only(pattern, text):
    hits = re.findall(pattern, text, re.M)
    return hits[0] if len(hits) == 1 else None


def only_line(pattern, head, text):
    """only() for a pattern that fits within one line and begins with ^ and then the text head. A log is long, and to find that text is much
    faster than to try the pattern at every place of it."""
    pattern, hits, at = re.compile(pattern, re.M), [], text.find(head)
    while at >= 0:
        if found := pattern.match(text, at):
            hits.append(found[1] if pattern.groups else found[0])
        at = text.find(head, at + 1)
    return hits[0] if len(hits) == 1 else None


def fields(line):
    tokens = [part.split('=', 1) for part in line.split() if '=' in part]
    if len(dict(tokens)) != len(tokens):
        raise ValueError('Repeated field')
    return dict(tokens)


def span(times):
    start, end = (exact(times[k]) for k in ('started_at', 'ended_at'))
    first = exact(times.get('first_token_at', start))
    if 0 < start <= first <= end and end > start:
        return 1000 * (end - start)


def block(text, tag, at):
    """A missing marker leaves a hole. Never count from the other end of the file."""
    text = re.split(r'^' + tag + r'ES_END\b', text, maxsplit=1, flags=re.M)[0]
    parts = re.split(r'^' + tag + r' (.*)$', text, flags=re.M)
    if not at or len(parts) <= 2 * at:
        return
    headers = [fields(s) for s in parts[1::2]]
    head = headers[at - 1]
    if head.get('pass') != str(at) or int(head.get('passes', at)) < at:
        return
    if sum(h.get('pass') == str(at) for h in headers) == 1:
        return head, parts[2 * at]


def observer(text, p):
    line = only_line(r'^PyTorchObserver (.*)$', 'PyTorchObserver ', text)
    if not line:
        return
    stats = mapping(json.loads(line))
    start, end = stats['inference_start_ms'], stats['inference_end_ms']
    if not valid(start) or not valid(end) or start >= end:
        return
    prompt, reply = stats['prompt_tokens'], stats['generated_tokens']
    read, write = stats.get('prefill_token_per_sec'), stats.get('decode_token_per_sec')
    if 'prompt_eval_end_ms' in stats:
        middle = stats['prompt_eval_end_ms']
        if not valid(middle) or not start < middle < end:
            return
        # The observer rounds the printed rates to six significant digits.
        precise = prompt * 1000 / (middle - start), reply * 1000 / (end - middle)
        if any(v is not None and not isclose(v, r, rel_tol=1e-5) for v, r in zip((read, write), precise)):
            return
        read, write = precise
    if read is None and write is None and same_counts(p, prompt, reply):
        return exact(end) - exact(start)
    if matches(p, prompt, reply, read, write):
        return exact(end) - exact(start)


def executorch(text, at, c, p):
    # The Android runner repeats the markers in stderr. Only stdout holds the observer.
    out = text.partition('===ENGINE_STDERR===')[0]
    if not re.search(r'^ET_PASS', out, re.M):
        if not c.get('passProgram') and not c.get('countedPass') and at in (None, 1):
            return observer(out, p)
        return
    part = block(out, 'ET_PASS', at)
    if not part:
        return
    _, body = part
    line = only_line(r'^ET_PASS_END (.*)$', 'ET_PASS_END ', body)
    if not line:
        return
    times = fields(line)
    if times.get('pass') != str(at):
        return
    runner = c.get('executorchRunner')
    if 'prompt_tokens' in times:
        a, b = int(times['prompt_tokens']), int(times['generated_tokens'])
        if runner == 'llama_main' or not matches(p, a, b, 1000 * a / float(times['prefill_ms']),
                                                1000 * b / float(times['generation_ms'])):
            return
    elif runner == 'gemma4_e2e_runner' or not observer(body.partition('ET_PASS_END ')[0], p):
        return
    return span(times)


def onnx(text, at, c, p):
    part = block(text, 'ORTGENAI_PASS', at)
    if not part:
        return
    times, body = part
    line = only_line(r'^ORTGENAI (.*)$', 'ORTGENAI ', body)
    _, opened, output = body.partition('[OUTPUT BEGIN]')
    if not line or (opened and '[OUTPUT END]' not in output):
        return
    report = fields(line)
    a, b = int(report['prompt_tokens']), int(report['gen_tokens'])
    if not matches(p, a, b, 1000 * a / float(report['prefill_ms']), float(report['decode_tps'])):
        return
    saved = mapping(c.get('engineReport'))
    for key in ('generator_ms', 'ttft_ms', 'decode_ms_total', 'prefill_ms'):
        if key in saved and exact(saved[key]) != exact(report[key]):
            return
    made = exact(report['generator_ms'])
    elapsed = span(times)
    if elapsed and made >= 0:
        return elapsed + made


def response(body, p):
    """The server sends intermediate rates too. Only the completed answer identifies the pass."""
    events = re.findall(r'^data: (.*)$', body, re.M)
    if len(events) < 2 or events[-1] != '[DONE]':
        return False
    for event in events[:-1]:
        final = json.loads(event)
        if not isinstance(final, dict) or 'error' in final or final.get('truncated'):
            return False
    if not any(choice.get('finish_reason') for choice in final['choices']):
        return False
    t = final['timings']
    if t.get('cache_n'):
        return False
    return matches(p, t['prompt_n'], t['predicted_n'], t['prompt_per_second'], t['predicted_per_second'])


def client(text, at, p, windows):
    if not at:
        return
    heading = rf'^===TWO_PASS pass {at} '
    suffix = r'(?: ceilings)?' if windows else ''
    start = only_line(heading + r'start (\d+\.\d+)' + suffix + '===$', '===TWO_PASS pass ', text)
    end = only_line(heading + r'end (\d+\.\d+)===$', '===TWO_PASS pass ', text)
    answer = only_line(rf'^===TWO_PASS answer {at}===$', '===TWO_PASS answer ', text)
    if not (start and end and answer and exact(end) > exact(start) > 0):
        return
    before, _, after = text.partition(answer)
    if not re.search(heading + r'start .*\n' + rf'(?:^===TWO_PASS pass {at} word .*\n)?'
                     + heading + 'end ', before, re.M):
        return
    if not response(after.partition('\n===TWO_PASS ')[0], p):
        return
    elapsed = 1000 * (exact(end) - exact(start))
    if windows:
        return Evidence(end=elapsed)
    # The phone starts the client process inside this interval. Both stamps are rounded.
    places = min(len(t.partition('.')[2]) for t in (start, end))
    return Evidence(limit=elapsed, room=Fraction(1000, 10 ** places))


STAMP = r'(\d+)\.(\d\d)\.(\d{3})\.(\d{3})'
# The text of the reply is printed into the same stream. A piece of it, line ends too, can stand between the stamp and the rest of a line, never another stamp.
SLOT = re.compile(STAMP + r' (?:(?!' + STAMP.replace('(', '(?:') + r')[\s\S]){0,200}?slot +([^:\n]+): id +(\d+) \| task (\d+) \| +([^\r\n]*)')
EVAL = re.compile(r'(prompt )?eval time =\s*([\d.]+) ms /\s*(\d+) (?:tokens|runs).*?([\d.]+) tokens per second')


def slot_stamp(mark):
    minutes, seconds, ms, us = map(int, mark.groups()[:4])
    return (minutes * 60 + seconds) * 1000 + ms + Fraction(us, 1000)


def slot_lines(text, at):
    """Keep the slot and task together even when another line cuts into the generated text."""
    groups = []
    for mark in SLOT.finditer(text):
        same = groups and mark.group(6, 7) == groups[-1][0].group(6, 7)
        if mark[8].startswith('processing task'):
            groups.append([mark])
        elif mark[8].startswith('new prompt,'):
            if same and groups[-1][0][8].startswith('processing task'):
                groups[-1] = [mark]
            else:
                groups.append([mark])
        elif same:
            groups[-1].append(mark)
    if at is None and len(groups) == 1:
        at = 1
    if at and 0 < at <= len(groups):
        return groups[at - 1]


def slot(text, at, p):
    group = slot_lines(text, at)
    if not group:
        return
    end = [m for m in group if m[5] == 'release' and m[8].startswith('stop processing')]
    if len(end) != 1 or end[0] != group[-1]:
        return
    limit = slot_stamp(end[0]) - slot_stamp(group[0])
    times = [EVAL.match(m[8]) for m in group if m[5] == 'print_timing' and 'eval time =' in m[8]]
    if limit <= 0 or len(times) != 2 or not all(times) or not times[0][1] or times[1][1]:
        return
    if any(n is not None and n != int(t[3]) for t, n in zip(times, (p[PROMPT], p[REPLY]))):
        return
    # In older Android records the CLI bracket has the rates and only the log has counts.
    bracket = only(r'\[ Prompt: ([\d.]+) t/s \| Generation: ([\d.]+) t/s \]', text)
    printed = bracket or [t[4] for t in times]
    if not all(agrees(s, rate) for s, rate in zip(printed, rates(p))):
        return
    if bracket and not all(agrees(s, t[4]) for s, t in zip(bracket, times)):
        return
    # The durations are printed to hundredths of a millisecond, the rates sometimes to tenths of a token/s.
    other = sum(exact(t[2]) for t in times) if bracket and all(exact(t[2]) > 0 for t in times) else None
    return Evidence(limit=limit, room=Fraction(1, 1000), durations=other)


def logged_time(path, runtime, platform, at, c, p):
    """Read only the pass that the record names, and only from the corresponding runner."""
    if not path or at == 0:
        return
    try:
        text = Path(path).read_text(encoding='utf-8', errors='replace')
        if runtime.startswith('executorch') and platform in ('android', 'mac'):
            # On the Mac the run index can count separate invocations of llama_main.
            index = 1 if platform == 'mac' and 'ET_PASS' not in text and 'runIndex' in c else at
            return Evidence(end=executorch(text, index, c, p))
        if runtime.startswith('onnxruntime-genai') and platform == 'android':
            return Evidence(end=onnx(text, at, c, p))
        if runtime.startswith('llama.cpp'):
            if '===TWO_PASS ' in text:
                if platform in ('android', 'windows'):
                    return client(text, at, p, platform == 'windows')
            elif platform in ('android', 'linux', 'windows'):
                return slot(text, at, p)
    except (OSError, ValueError, ArithmeticError, KeyError, TypeError, AttributeError):
        # A partial report supplies no clock. The record's own times still stand.
        return


def package_clock(runs, at, m, p):
    """The package times a call in seconds. Streaming runs can give only a limit."""
    run = runs[at - 1]
    if any('pass' in r and (type(r['pass']) is not int or r['pass'] != i)
           for i, r in enumerate(runs, 1)):
        return
    read, write = (run.get('last_' + kind + '_tokens_per_second') for kind in ('prefill', 'decode'))
    prompt, reply = run.get('last_prefill_token_count'), run.get('last_decode_token_count', p[REPLY])
    if not valid(read) or not valid(write) or not matches(p, prompt, reply, read, write):
        return
    if seconds := amount(run.get('seconds')):
        return Evidence(end=1000 * seconds)
    if at < len(runs):
        return Evidence(limit=package_limit(run, runs[at], m))


def use_log(clock, evidence, p):
    if not evidence:
        return
    if not p.get('ran_on'):
        clock.end = clock.end or evidence.end
    if evidence.limit:
        upper = evidence.limit + evidence.room
        clock.returned = min(clock.returned or upper, upper)
        clock.printed = evidence.durations


def console_clock(clock, records, at, m, p):
    if at is None and len(records) == 1:
        at = 1
    logged = records[at - 1] if at and 0 < at <= len(records) else None
    if isinstance(logged, dict):
        use_log(clock, package_clock(records, at, m, p), p)
    elif logged and logged.matches(p[PROMPT], p[REPLY], p[VALUES]):
        clock.logged = logged
        if logged.limit:
            # The console prints the first step to hundredths of a second.
            upper = logged.limit + (5 if logged.step else 1)
            clock.returned = min(clock.returned or upper, upper)
    else:
        clock.rejected = bool(records and not isinstance(records[0], dict))
