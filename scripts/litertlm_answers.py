#!/usr/bin/env python3
"""Ask a LiteRT-LM file the four short questions of answer_check.py on the CPU, through LiteRT-LM's Python package.

The answers are greedy and without thinking, each in a conversation of its own. One line that starts with LITERTLM_ANSWERS
holds them: [[text, did the limit cut it], ...]. The CPU keeps the same weight cache as the benchmark. Nothing is timed.
run_linux_cpu.py puts the verified, unpacked package on PYTHONPATH and reads the line.
"""
import argparse
import json

import litert_lm

import answer_check
from engine_settings import settings

MARK = "LITERTLM_ANSWERS "


def answers(engine, record):
    for question, _ in answer_check.QUESTIONS:
        turn = settings("conversation", litert_lm, answer_check.LIMIT, "answers")
        record.update(turn.record)
        with engine.create_conversation(**turn.options) as chat:
            text = str(chat.send_message(question).contents)
            # chat.token_count leaves out a thought that the engine hides, and that can use up the limit alone.
            yield text, answer_check.reply_tokens(chat) >= answer_check.LIMIT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--threads", type=int, required=True)
    parser.add_argument("--context", type=int, required=True)
    parser.add_argument("--cache-dir", required=True)
    args = parser.parse_args()
    plan = settings("package", litert_lm, "cpu", args.context, args.cache_dir, args.threads, api="answers")
    with litert_lm.Engine(args.model, **plan.options) as engine:
        rows = list(answers(engine, plan.record))
        print("\nANSWER_SETTINGS " + json.dumps({"engineSettings": plan.record}), flush=True)
        print(MARK + json.dumps(rows), flush=True)


if __name__ == "__main__":
    main()
