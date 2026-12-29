"""Clocks of one launch of Google's Python package on Linux and Windows."""
import ctypes
import dataclasses
import math


def chat_times(conversation, ready, start, first):
    """Place the start of loading on the program's clock, then time the first token from the call."""
    from litert_lm import _ffi

    info = dataclasses.asdict(conversation.get_benchmark_info())
    token = ready - info["init_time_in_second"] + info["init_to_first_token_time_in_second"] - start
    # The package counts prompt passes but leaves the count out of BenchmarkInfo.
    lib = conversation._lib
    raw = _ffi.create_checked(lib, "litert_lm_conversation_get_benchmark_info", conversation._ptr)
    try:
        turns = _ffi.get_checked(lib, "litert_lm_benchmark_info_get_num_prefill_turns", ctypes.c_size_t, raw)
    finally:
        lib.litert_lm_benchmark_info_delete(raw)
    return dict(info, prefill_turns=turns, first_token_in_second=token, first_text_in_second=first)


def mtp_report(stats):
    """What the helper did in one conversation, from the final message's executor stats."""
    rounds, guessed = stats.get("mtp_rounds"), stats.get("mtp_num_draft_tokens")
    if guessed is not None:
        report = {"where": "inside", "guessedTokens": guessed}
        if (accepted := stats.get("mtp_num_accepted_tokens")) is not None:
            report["acceptedTokens"] = accepted
            if guessed:
                report["acceptedPct"] = round(100 * accepted / guessed, 1)
        if rounds and (emitted := stats.get("mtp_emitted_tokens")) is not None:
            report["tokensPerRound"] = round(emitted / rounds, 2)
        return report


def _positive(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def first_times(row, chat, clock):
    """Return measured fields, a clock label and the next benchmark offset. Keep the reported sum where no call was timed.

    The benchmark clock starts at loading. Subtract loading once and both phases of every earlier pass.
    Gaps between passes remain in the bound. A missing duration breaks that clock for every later pass.
    """
    fields, label, first = {}, None, None
    count, rate = row.get("last_prefill_token_count"), row.get("last_prefill_tokens_per_second")
    prompt = count / rate if _positive(count) and _positive(rate) else None
    if chat:
        token, text = row.get("first_token_in_second"), row.get("first_text_in_second")
        if "prefill_turns" in row:
            turns = row["prefill_turns"]
            if turns != 1:
                raise ValueError(f"LiteRT-LM read the message in {turns} prompt passes, not in 1: the speed it reports is the "
                                 f"last pass's alone ({count} tokens), not the prompt's")
            fields["prefillTurns"] = turns
        if "first_token_in_second" in row:
            if not (_positive(token) and _positive(text) and token < text + 0.01):
                raise ValueError(f"LiteRT-LM's first token at {token} s does not go with its first text at {text} s")
            first = token
            fields.update(firstTokenLatencyMS=token * 1000, firstTextLatencyMS=text * 1000)
        elif _positive(text):
            first, label = text, "call to first text"
            fields["firstTokenLatencyMS"] = text * 1000
    else:
        end = row.get("init_to_first_token_time_in_second")
        made, speed = row.get("last_decode_token_count"), row.get("last_decode_tokens_per_second")
        if not (_positive(clock) and prompt and _positive(made) and _positive(speed)):
            clock = None
        else:
            if _positive(end):
                first = end - clock
            clock += prompt + made / speed
    if prompt and first and first > prompt:
        fields["firstStepAtMostMS"] = (first - prompt) * 1000
    return fields, label, clock
