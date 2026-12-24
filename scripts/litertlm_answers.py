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

MARK = "LITERTLM_ANSWERS "


def answers(engine):
    for question, _ in answer_check.QUESTIONS:
        with engine.create_conversation(sampler_config=litert_lm.SamplerConfig(top_k=1, temperature=0.0),
                                        max_output_tokens=answer_check.LIMIT,
                                        extra_context={"enable_thinking": False}) as chat:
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
    with litert_lm.Engine(args.model, backend=litert_lm.interfaces.CPU(thread_count=args.threads),
                          max_num_tokens=args.context, cache_dir=args.cache_dir, enable_benchmark=True) as engine:  # it counts then
        # On a line of its own, whatever the engine's log wrote before it.
        print("\n" + MARK + json.dumps(list(answers(engine))), flush=True)


if __name__ == "__main__":
    main()
