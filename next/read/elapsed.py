"""Time from the question to the return, using only this pass's clocks."""
import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
from fractions import Fraction
from math import isclose
from typing import Optional

from ..measurements import bounded_total, clock_reading, exact, lower_time, valid as positive
from .call_clock import came_back, ran_on, returned
from .elapsed_log import Turn, amount, consoles
from .end_log import console_clock, logged_time, pass_index, use_log
from .fields import DECODE, ESTIMATE, HOW, N, PASSES, PREFILL, PROMPT, REPLY, TIMED, TOTAL, TTFT, V, VALUES
from .identity import mapping, word


def rounded_time(ms):
    """Twelve significant digits for a launch, once all the clocks of a pass have been combined."""
    with localcontext() as context:
        context.prec = 12
        context.rounding = ROUND_HALF_EVEN
        value = float(Decimal(ms.numerator) / Decimal(ms.denominator))
    return value if positive(value) else None


def timed(ms):
    return {V: ms, HOW: TIMED}


def loop(count, speed):
    """The fast end of a speed gives the short end of a time."""
    if not count:
        return timed(0)
    if not speed:
        return None

    def duration(k):
        rate = speed.get(k)
        return 1000 * exact(count) / exact(rate) if rate else None

    elapsed = timed(duration(V))
    if speed[HOW] == ESTIMATE:
        elapsed.update(how=ESTIMATE, low=duration('high'), high=duration('low'))
    elif speed[HOW] == 'outside':
        elapsed[HOW] = 'outside'
    return elapsed


def combined(*parts, least=None, most=None, made=True):
    """Check and round a total. A single part can itself be a sum of logged durations."""
    if not all(parts):
        return None

    def end(k):
        amounts = [p.get(k) if p[HOW] == ESTIMATE else p[V] for p in parts]
        return None if None in amounts else sum(map(exact, amounts))

    result = timed(end(V))
    if made:
        result['made'] = True
    if any(p[HOW] == ESTIMATE for p in parts):
        result.update(how=ESTIMATE, low=end('low'), high=end('high'))
    elif any(p[HOW] == 'outside' for p in parts):
        result[HOW] = 'outside'
    result = bounded_total(result, least, most)
    if not result:
        return None
    for key in (V, 'low', 'high'):
        if result.get(key) is not None:
            result[key] = rounded_time(exact(result[key]))
    return result if result[V] else None


def ends_before(total, first, delay=0):
    """No reply is complete before its first token. Even the latest end of the time has to lie behind the earliest first token."""
    latest = total.get('high') if total[HOW] == ESTIMATE else total[V]
    return bool(first and latest and exact(latest) < delay + exact(lower_time(first) or 0))


def floor(prompt, reply, last):
    """Both timed loops must fit in the reply."""
    if prompt and reply and prompt[HOW] == reply[HOW] == TIMED:
        loops = prompt[V] + reply[V]
        return max(last or 0, loops)
    return last


def same_step(first, read, reply, steps):
    """Recognize the linked estimates made by engines.at_first_token with no clock.

    The mean step added to the prompt is exactly what was taken off the reply.
    Compare the two differences allowing for the runner's floating point divisions.
    """
    if not all(p and p[HOW] == ESTIMATE for p in (first, read, reply)):
        return False
    if not (first.get('low') and read['low'] and reply['high']):
        return False
    if first.get('high') or read['high'] or reply['low']:
        return False
    step = reply[V] / steps
    return (isclose(first['low'], read['low']) and isclose(first[V], read[V])
            and isclose(exact(first[V]) - read['low'], step)
            and isclose(reply['high'] - reply[V], step))


def current_result(p, runtime, program, outside):
    """Form 1 normally gives the speed after the first token and counts the whole reply."""
    if runtime == 'llama.cpp' and program == 'llama-bench':
        return None       # Separate processes time the two phases.
    v, n = p[VALUES], p.get(REPLY)
    start, last, end = (amount(outside.get(k)) for k in ('first_text_ms', 'last_text_ms', 'end_ms'))
    if start and last and start > last:
        return None
    last = last or start
    first, rate, prompt = (clock_reading(v.get(k)) for k in (TTFT, DECODE, PREFILL))
    count = p.get(PROMPT)
    read = loop(count, prompt) if type(count) is int and count > 0 else None
    if end and max(last or 0, exact(lower_time(first or read) or 0)) > end:
        return None
    if end:
        # The wrapper timed the stream from sending the question through completion.
        return combined(timed(end), made=False)
    if TOTAL in v:
        # Keep a stated time and its original precision, including both estimate ends.
        stated = {k: value for k, value in clock_reading(v[TOTAL]).items() if k != 'made'}
        return None if ends_before(stated, first or read) else bounded_total(stated, float(last) if last else None)
    if type(n) is not int or n < 1:
        return None
    if n == 1:
        return combined(first or read, least=last)
    # The ExecuTorch Gemma report divides all tokens by the time after the first pick.
    steps = n if runtime == 'executorch' and program == 'gemma4_e2e_runner' else n - 1
    reply = loop(steps, rate)
    if same_step(first, read, reply, steps):
        first, reply = timed(read['low']), timed(reply['high'])
    return combined(first or read, reply, least=floor(read, reply, last))


def save(p, result, defer=False):
    # Mark a refusal before a short reply loses the speed that could recreate it.
    if not result and TTFT in p[VALUES] and p.get(REPLY) and (DECODE in p[VALUES] or p[REPLY] == 1):
        p['total_unavailable'] = True
    if defer:
        p['_total'] = result
    else:
        publish(p, result)


def publish(p, result):
    if result:
        p[VALUES][TOTAL] = result
        p.pop('total_unavailable', None)
    else:
        p[VALUES].pop(TOTAL, None)


def finish_totals(launches):
    """Choose and validate passes using their original readings, then publish the times."""
    for x in launches:
        for p in x[PASSES]:
            if '_total' in p:
                result = p.pop('_total')
                if result or p[VALUES].get(TOTAL, {}).get(V):
                    publish(p, result)


def clock_count(value):
    """Read an integral count for the clock without changing what the pass reports."""
    from .wrong import amount as number
    n = number(value)
    return int(n) if type(n) is float and n.is_integer() else n


def current_total(p, runtime, program, outside, defer=False):
    counts = {key: clock_count(p.get(key)) for key in (PROMPT, REPLY)}
    save(p, current_result(dict(p, **counts), runtime, program, outside), defer)


def text_time(m, count):
    """The wall rate counts gaps between pieces of text, even when some tokens gave no text."""
    rate, texts = amount(m.get('decodeTokensPerSecondWallClock')), amount(m.get('streamedChunkCount'))
    prompt = amount(m.get('promptTokensPerSecondWallClock'))
    if count and prompt and texts and (rate or texts == 1):
        return 1000 * (count / prompt + ((texts - 1) / rate if rate else 0))
    return None


def between_texts(p, last):
    """Does this reply speed count from the first text? Some records of the older app hold the engine's own speed, which does not reach from the first text to the last."""
    first, reply = p[VALUES].get(TTFT), loop(p[REPLY], p[VALUES].get(DECODE))
    return not (first and reply and last) or abs(exact(first[V]) + reply[V] - last) <= 1     # ms: the first text is told in whole ones


def apple_text(d, m, platform, native):
    """Recognize the app by its runner, independently of optional wall and chunk readings."""
    if platform not in ('mac', 'ios') or native:
        return False
    harness = word(mapping(d.get('provenance')).get('harness'))
    program = word(d.get('program'))
    if harness.endswith('.py') or program.startswith(('llama-cli', 'llama-server', 'llama-bench')):
        return False
    stamp = word(m.get('harnessStamp'))
    if ('protocol-' in stamp or 'xcframework' in word(d.get('engineArtifact'))
            or mapping(d.get('conditions')).get('firstTokenClock') == 'call to first text'):
        return True
    # The iPhone runners for ONNX and ExecuTorch count the reply separately from the prompt pick.
    if platform == 'ios' and word(d.get('runtime')).startswith(('onnxruntime-genai', 'executorch')):
        return True
    return None


def uses_all_tokens(runtime, app, native, m, c, version):
    """Return None if neither the runner nor its task identifies the numerator."""
    if runtime.startswith('litert-lm'):
        return True         # Both the engine and the old app divide by the time of all N tokens.
    if runtime.startswith('executorch'):
        # llama_main records the loop count itself. Gemma divides by the full token count.
        runner = word(c.get('executorchRunner'))
        if runner:
            return {'llama_main': True, 'gemma4_e2e_runner': True, 'et_native_bench': False}.get(runner)
        return True if app else None
    if runtime.startswith('onnxruntime-genai'):
        return app          # Only the test app omits the prompt's pick from the count.
    if runtime == 'mlx' or runtime.startswith('mlx-'):
        # Python and Swift divide by all tokens, except when Swift timed an uncounted stop.
        return not (runtime.startswith('mlx-swift') and m.get('stopReason') == 'stop')
    if runtime.startswith('llama.cpp'):
        if runtime.startswith('llama.cpp-drafter-'):
            return False    # The server already reports steps after the first pick.
        if app is None:
            return None
        if app:
            return m.get('stopReason') != 'stop'
        return not native and 0 < version < 11469  # The early command line includes the first pick.
    if runtime.startswith('core-ai'):
        return app          # Only the native benchmark uses N - 1.
    return None


def reply_window(n, rate, all_tokens):
    """A missing runner leaves a range of one step, even at an exact rate."""
    if all_tokens is not None:
        return loop(n if all_tokens else n - 1, rate)
    if rate:
        short, long = loop(n - 1, rate), loop(n, rate)
        return dict(how=ESTIMATE, v=(short[V] + long[V]) / 2,
                    low=lower_time(short), high=long.get('high', long[V]))


def remaining(reply, step, inside):
    """How much of the reply clock lies after a measured first token?"""
    if not reply:
        return None
    if inside is not None:
        if inside > reply[V] or inside > step:
            return None
        rest = dict(reply, v=reply[V] - inside)
        for k in ('low', 'high'):
            if reply.get(k) is not None:
                rest[k] = max(0, reply[k] - inside)
        return rest
    # The whole step or none of it could have lain inside the reply.
    low, high = lower_time(reply), reply.get('high', reply[V])
    return dict(how=ESTIMATE, low=max(0, low - step) if low else 0, high=high,
                v=reply[V] - min(step, reply[V]) / 2)


@dataclass
class Clock:
    raw: dict
    all_tokens: Optional[bool]
    from_prompt: bool
    prompt_is_first: bool
    before: Fraction
    last: Optional[Fraction]
    returned: Optional[Fraction]
    logged: Optional[Turn]
    decode_ms: Optional[Fraction]
    whole: Optional[Fraction]
    step: Optional[Fraction]
    inside: Optional[Fraction]
    end: Optional[Fraction] = None
    printed: Optional[Fraction] = None
    rejected: bool = False
    corrected: Optional[dict] = None

    def first_token(self, values):
        if self.whole:
            return timed(float(self.whole))
        own = self.raw.get(TTFT)
        if own and (self.before or own[HOW] == ESTIMATE):
            return own
        if self.corrected is not None:
            values = self.corrected
        return clock_reading(values.get(TTFT))

    def engine_time(self, n, prompt, reply, first):
        """The prompt ends before the first pick. Use the same pass for both clocks."""
        t = self.logged
        opened, limit = self.before, self.returned
        step, inside = self.step, self.inside
        if t:
            opened, prompt, reply = t.opened, timed(t.prompt_ms), timed(t.reply_ms)
            if t.step:
                step, inside = t.step, t.inside
        if self.whole and prompt:
            step = self.whole - opened - prompt[V]
            if step < 0:
                return None
        if step is not None and prompt:
            first_ms = self.whole or opened + prompt[V] + step
            rest = timed(0) if n == 1 else remaining(reply, step, inside)
            return combined(timed(first_ms), rest, least=self.last, most=limit)
        if first and (n == 1 or not prompt):
            return combined(first, loop(n - 1, self.raw.get(DECODE)), least=self.last, most=limit)
        # With no measured first step, the engine already includes it in the reply.
        return combined(timed(opened), prompt, reply, least=self.last, most=limit)

    def result(self, p):
        """Total time ends when the call has come back. Where no clock says when, it is the sum up to the last token."""
        if self.end:
            first = self.whole or lower_time(self.raw.get(TTFT)) or 0
            if max(self.last or 0, self.before + exact(first)) > self.end + 1:
                return None
            if TOTAL not in self.raw:
                return combined(timed(self.end), made=False)
        result = self.summed(p)
        if not result and self.printed:
            return combined(timed(self.printed), least=self.last, most=self.returned)
        return result

    def summed(self, p):
        values, count = p[VALUES], p[REPLY]
        first = self.first_token(values)
        prompt = loop(p[PROMPT], self.raw.get(PREFILL)) if p[PROMPT] else None
        if not first and self.prompt_is_first:
            first = prompt
        if first and (not self.from_prompt or self.whole or not prompt or count == 1):
            if self.returned and self.before + exact(lower_time(first) or 0) > self.returned:
                return None
        if TOTAL in self.raw:
            stated = self.raw[TOTAL]
            return None if ends_before(stated, first, self.before) else combined(stated, least=self.last, most=self.returned, made=False)
        reply = reply_window(count, self.raw.get(DECODE), self.all_tokens)
        if self.decode_ms:
            reply = timed(self.decode_ms)
        if self.from_prompt:
            if self.printed and self.step is None and not self.whole:         # the log prints the two times to more places than the two speeds
                return combined(timed(self.before + self.printed), least=self.last, most=self.returned)
            return self.engine_time(count, prompt, reply, first)
        if count == 1:
            return combined(timed(self.before), first, least=self.last, most=self.returned)
        least = floor(prompt, reply, self.last)
        return combined(timed(self.before), first, reply, least=least, most=self.returned)


def exported(raw, c):
    """Read the embedded form 1 pass before falling back to its projected legacy fields."""
    from .new import measures
    data = mapping(c.get('next'))
    launch, p = mapping(data.get('launch')), mapping(data.get('pass'))
    if p and launch:
        values = {**raw, **mapping(p.get(VALUES))}
        original = dict(p, values={k: mapping(v).copy() for k, v in values.items()})
        measures(original, launch, mapping(p.get('outside')))
        return original[VALUES].get(TOTAL)
    return raw.get(TOTAL)


def clock_for(row, d, p, m, own):
    runtime, meta = word(d.get('runtime')), row['_']
    platform, native = meta['plat'], meta['forced']
    release = word(d.get('engineVersion') or d.get('release'))
    build = re.match(r'b(\d{1,8})\b', release)
    version = int(build[1]) if build else 0
    apple = platform in ('ios', 'mac')
    app = apple_text(d, m, platform, native)
    raw = {k: clock_reading(v) for k, v in p[VALUES].items()}
    whole, before = amount(m.get('questionToFirstTokenMS')), 0
    # Android ONNX starts its partial clock after making the generator.
    if not whole and platform == 'android' and runtime.startswith('onnxruntime-genai'):
        before = amount(mapping(own.get('engineReport')).get('generator_ms')) or 0
    # LiteRT-LM normally times the first pick in the reply. In most records of the older app timing starts at first text.
    lite, last = runtime.startswith('litert-lm'), text_time(m, p[PROMPT])
    old_app = app is not False and re.match(r'v?0\.1[6-9]\b', release) and between_texts(p, last)
    # Earlier Apple llama.cpp starts decoding before the first text. The CLI prompt includes the pick.
    llama = runtime.startswith('llama.cpp') and not native
    early = llama and app and 0 < version <= 12359
    cli = llama and platform in ('android', 'windows') and TTFT not in raw
    # These native app prompt timers stop at the token. Separate llama-bench trials do not.
    separate = 'llama-bench' in (word(d.get('program')) + ' ' + word(d.get('engineArtifact')))
    at_pick = cli or (apple and native and not separate and runtime.startswith(('llama.cpp', 'core-ai', 'mlx')))
    inside = m.get('firstStepInReplyMS')
    inside = exact(inside) if type(inside) in (float, int) and (inside == 0 or positive(inside)) else None
    span = amount(m.get('decodeSeconds'))
    cut = lite and app is not False and not native and ran_on(m, last)          # only the test app on a Mac or an iPhone cuts
    if cut:
        p['ran_on'] = True
        raw.pop(TOTAL, None)
    return Clock(raw=raw, all_tokens=uses_all_tokens(runtime, app, native, m, mapping(d.get('conditions')), version),
                 from_prompt=bool(lite and not old_app or (early or cli) and not whole), prompt_is_first=at_pick,
                 before=before, last=last, returned=returned(m, own, runtime, native), logged=None,
                 decode_ms=span and 1000 * span, whole=whole, step=amount(m.get('firstStepMS')) if lite else None,
                 inside=inside, end=came_back(d, m, own, native, cut))


def remember(row, d):
    """Save each pass's clocks before the summary changes the rates for display."""
    meta, c = row['_'], mapping(d.get('conditions'))
    runtime, platform = word(d.get('runtime')), meta['plat']
    # The LiteRT-LM console prints durations beside the rounded rates.
    lite = runtime.startswith('litert-lm')
    log = word(mapping(d.get('provenance')).get('rawLog'))
    records = consoles(log) if lite and log else []
    for p in row[PASSES]:
        m = p.pop('_metrics')
        own = c if not meta['embedded'] or meta['warmup'] and p[N] == 2 else {}
        if word(m.get('harnessStamp')).split('+')[0] == 'next-run-1' and mapping(own.get('next')):
            p['_exported'] = exported(p[VALUES], own)
            continue
        at = pass_index(meta, c, p)
        clock = p['_elapsed'] = clock_for(row, d, p, m, own)
        if lite:
            console_clock(clock, records, at, m, p)
        elif runtime.startswith(('executorch', 'llama.cpp')) or platform == 'android' and runtime.startswith('onnxruntime-genai'):
            use_log(clock, logged_time(log, runtime, platform, at, own, p), p)


def verified_rows(table):
    """Keep replaced console blocks out of the first token used for the total alone."""
    for row, p, summary in table:
        clock = p.get('_elapsed')
        if clock and clock.rejected:
            summary = dict(summary, first_step_ms=float(clock.step) if clock.step else None,
                           first_step_in_reply_ms=float(clock.inside) if clock.inside is not None else None,
                           first_step_warm_ms=None, ttft_before_ms=None)
        yield summary


def total(p):
    """Use the engine clocks of an older pass while its short reply speed is still present."""
    if '_exported' in p:
        save(p, p.pop('_exported'), defer=True)
        return
    clock = p.pop('_elapsed', None)
    if p.get('ran_on'):         # Nobody knows when the reply that was asked for would have come back.
        p['total_unavailable'], p['_total'] = True, None
        return
    if not p[REPLY]:
        return
    if not clock:
        current_total(p, None, None, {})
    else:
        save(p, clock.result(p), defer=True)
