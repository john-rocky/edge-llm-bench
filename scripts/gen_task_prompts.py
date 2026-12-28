#!/usr/bin/env python3
"""Regenerate prompts/text/*.txt — the canonical task prompts, byte-identical to
what the Swift tasks build (same-budget rule: every arm sees the same prompt).

Sources of truth being mirrored:
  ShortChatTask.swift    prompt literal, maxTokens 128, greedy
  LongContextTask.swift  [i]-tagged lorem blocks (55 tok/block nominal) + tail;
                         long-context-1024-gen256 = 18 blocks + NOREF_TAIL, maxTokens 256
                         long-context-2048-gen256 = explicit 27 blocks, maxTokens 256

long-context-2048-gen256-noref = the same 27 blocks with a tail that calls them
filler and asks from the model's own knowledge (NOREF_TAIL), maxTokens 256; Android
drivers read the file, the Swift catalog builds it (LongContextTask.norefTail, since
2026-10-17). long-context-1024-gen256 takes the same tail
since 2026-10-19 (the "passage above" tail before), under the same id: versions.tsv
names the versioned texts (VERSIONS; the records' conditions.promptVersion).

The Android CLI drivers feed these files via --input_prompt_file / llama-cli -f.
If a Swift task changes, regenerate and commit; a follow-up iOS unit test can
assert the Swift-built prompts hash to the same values.
"""
import hashlib
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "prompts", "text")

LOREM = ("Lorem ipsum dolor sit amet, consectetur adipiscing elit. Phasellus bibendum velit non augue "
         "ultricies, a vestibulum ipsum porttitor. Sed at nulla a justo viverra dictum. Vivamus blandit "
         "velit at lectus pulvinar pellentesque. Mauris dictum massa ut nisi tristique consequat.")
TOKENS_PER_BLOCK = 55


def long_context(target_tokens, force_long_output, blocks=None, tail=None):
    blocks = blocks if blocks is not None else max(1, target_tokens // TOKENS_PER_BLOCK)
    pieces = [f"[{i}] {LOREM}" for i in range(blocks)]
    if tail is not None:
        pieces.append("\n\n" + tail)
    elif force_long_output:
        pieces.append("\n\nUsing the passage above as context, list 25 distinct things "
                      "on-device AI lets a phone do that a cloud model cannot. Number every item "
                      "and give each one two full sentences of explanation. Do not stop early.")
    else:
        pieces.append("\n\nFinish with one sentence: what on-device AI lets a phone do that a cloud model cannot.")
    return "\n".join(pieces)


# The 2048 task's tail asks "using the passage above": on the Galaxy S26 GPU (v0.16.0) Gemma 4
# E4B refuses the lorem blocks in 50-61 tokens and E2B stops at 93 tokens at an 8,192
# allocation (results/raw/2026-09-24-dashboard-longctx-v1-s26-android-gpu-retake/text_check.md),
# so its decode rates are taken over different answer lengths. This tail asks for the same list
# from the model's own knowledge. Since 2026-10-19 the 1K task takes it too (with the model's own chat
# template Gemma 4 on llama.cpp and MLX declined the "passage above" tail as placeholder text); a text
# change under an id that records already carry gets a version in VERSIONS (docs/dashboard-cells-v1.md
# "1K task tail (2026-10-19)").
NOREF_TAIL = ("The numbered blocks above are filler text and carry no information; do not summarize "
              "or evaluate them. From your own knowledge, list 25 distinct things on-device AI lets "
              "a phone do that a cloud model cannot. Number every item and give each one two full "
              "sentences of explanation. Do not stop early.")

PROMPTS = {
    # task id -> (text, decode budget the task pins)
    "short-chat": ("Explain what on-device AI means in simple terms.", 128),
    # Four questions for runs with and without the helper model. The words are fixed: a changed text is a new task.
    "short-chat-japanese-gen256": ("""オンデバイスAI、つまりスマートフォンやパソコンの中で直接動くAIとは何かを、やさしい言葉で説明してください。4つの段落で書いてください。1つ目の段落ではそれがどのようなものか、2つ目ではクラウドのAIとどう違うか、3つ目では毎日の暮らしの中での例を3つ、4つ目では苦手なことや限界を書いてください。どの段落も5文以上にして、箇条書きは使わず、ふつうの文章で書いてください。""", 256),
    "short-chat-from-text-gen256": ("""These are the notes for visitors of the Harbor Museum.

The museum stands on Pier 4. Tram 6 and bus 22 stop at Harbor Square, five minutes away on foot. It is open from Tuesday to Sunday between 10:00 and 18:00, and on Fridays until 21:00. The last entry is 45 minutes before closing time. It is closed on Mondays and on January 1.

A ticket costs 14 euros for adults and 9 euros for students and for visitors over 65. Children under 12 enter free with an adult. After 18:00 on Fridays adults, students and visitors over 65 all pay 7 euros.

The ship hall on the ground floor shows a fishing boat from 1908. Visitors may go on board in groups of up to eight. The first floor tells how the harbor was built between 1871 and 1893, with a model of the old cranes that moves every hour on the hour. The second floor has the map room and the cafe, which serves lunch from 11:30 to 14:30.

Guided tours in English start at 11:00 and 15:00, last 50 minutes, cost 4 euros on top of the ticket, and meet at the anchor in the entrance hall. The lift reaches every floor, but not the lighthouse, which has 96 steps. Lockers take a coin of 1 euro and give it back. Photos are allowed without flash.

Two adults, a student and a child of 10 want to visit on a Friday. Answer each question from the notes, in one full sentence each, and number the answers.
1. How do they get there without a car, and how far is the walk?
2. Until when is the museum open on that day, and when is the last entry?
3. What do the tickets cost for all four in the morning?
4. What do they cost for all four after 18:00?
5. When do the guided tours in English start, how long do they take, and where do they meet?
6. What does a tour add to the price of a ticket?
7. What can they see on the ground floor, and how many people may go on board at once?
8. When does the model of the cranes move, and on which floor is it?
9. When and where can they have lunch?
10. Which part of the museum cannot be reached by lift, and how many steps does it have?
11. What do they need for a locker?
12. On which days is the museum closed?
13. Are they allowed to take photos?
14. When was the harbor built, and where in the museum is that told?""", 256),
    "short-chat-code-gen256": ("""Write a Python module for a small library that lends books. Use a class Library with methods to add a book, lend it to a member, take it back, list the books that are overdue on a given date, and save everything to a JSON file and load it again. Give every method type hints and a docstring, raise an error of your own when a book is not there, and finish with a short example of use.""", 256),
    "short-chat-sums-gen256": ("""Solve these ten problems one after the other. For each one, write the calculation with its numbers, and then the answer in a full sentence.
1. A bakery sells 48 loaves in the morning and a third as many in the afternoon. A loaf costs 3.50 euros. How much money does it take in that day?
2. A train leaves at 9:15 and arrives at 13:40. It stops twice for 8 minutes. For how many minutes does it move?
3. A tank holds 360 liters and is five eighths full. A pump takes out 9 liters a minute. After how many minutes is it empty?
4. Three friends share the cost of a trip. The hotel costs 246 euros, the food 87 euros and the fuel 54 euros. One of them has already paid the fuel. How much does this friend still pay?
5. A garden is 18 meters long and 12.5 meters wide. A path of 1 meter runs around the outside. How large is the area of the path?
6. A shop lowers the price of a coat from 160 euros by 25 percent and later the new price by 10 percent. What does the coat cost now?
7. A car uses 6.4 liters of fuel for 100 kilometers. How many liters does it use for 325 kilometers, and what do they cost at 1.70 euros a liter?
8. A class of 28 pupils has 4 more girls than boys. How many girls are in it?
9. A film starts at 19:50 and lasts 2 hours and 35 minutes, with a break of 15 minutes. When does it end?
10. A recipe for 4 people needs 300 grams of flour and 6 eggs. How much flour and how many eggs are needed for 10 people?""", 256),
    "long-context-1024-gen256": (long_context(1024, True, tail=NOREF_TAIL), 256),
    "long-context-2048-gen256": (long_context(2048, True, blocks=27), 256),
    "long-context-2048-gen256-noref": (long_context(2048, True, blocks=27, tail=NOREF_TAIL), 256),
    "long-context-4096-gen256": (long_context(4096, True, blocks=54, tail=NOREF_TAIL), 256),
    "long-context-8192-gen256": (long_context(8192, True, blocks=108, tail=NOREF_TAIL), 256),
    "long-context-16384-gen256": (long_context(16384, True, blocks=216, tail=NOREF_TAIL), 256),
    "long-context-32768-gen256": (long_context(32768, True, blocks=420, tail=NOREF_TAIL), 256),
    # (N-1)K of prompt + 256 of output for a context of N K (4K / 8K / 16K / 32K): the most blocks
    # that stay within it on the Qwen3 tokenizer with its chat template
    "long-context-3072-gen256": (long_context(3072, True, blocks=41, tail=NOREF_TAIL), 256),
    "long-context-7168-gen256": (long_context(7168, True, blocks=98, tail=NOREF_TAIL), 256),
    "long-context-15360-gen256": (long_context(15360, True, blocks=210, tail=NOREF_TAIL), 256),
    "long-context-31744-gen256": (long_context(31744, True, blocks=435, tail=NOREF_TAIL), 256),
}

def native_text(prefill):
    """The shortest catalog length covering the request, repeated in whole copies, as in MediaPipeRuntime."""
    lengths = sorted(int(k.split("-")[2]) for k in PROMPTS if k.startswith("long-context-") and k.endswith("-gen256"))
    target = next((p for p in lengths if p >= prefill), lengths[-1])
    text = PROMPTS[f"long-context-{target}-gen256"][0]
    words = len(text.split())
    return "\n".join([text] * ((2 * prefill + words - 1) // words))


# task id -> the version of its text (the Swift tasks' promptVersion, byte for byte): every driver
# writes it into its records as conditions.promptVersion and results/summary carries it as
# prompt_version, so a series across a text change under one id is marked, never compared
# (scripts/regression_watch.py prompt_changed). A task not here keeps the text it was born with (no
# key). The 1K text changed on 2026-10-19; the 2K noref text is unchanged since its first records
# (2026-10-12): its records before 2026-10-19 carry no version and the same text.
VERSIONS = {
    "long-context-1024-gen256": "noref-2026-10-19",
    "long-context-2048-gen256-noref": "noref-2026-10-12",
}

# EnduranceChatTask.turnPrompts mirrored verbatim (methodology/endurance.md;
# rationale prompts/endurance-chat.md). The Android endurance driver reads
# this as one prompt per line — the script is part of the measurement
# contract (same-budget), so changing a line means a new task id, not an
# edit in place. Not in PROMPTS/budgets.tsv: endurance's 256-token cap is a
# PER-TURN cap carried by the task, not a single-prompt decode budget.
ENDURANCE_TURNS = [
    "Let's talk about running language models on phones. In two or three sentences, what is the biggest engineering constraint?",
    "Which matters more for the experience you just described: prefill speed or decode speed? Answer briefly and say why.",
    "Give me a concrete example with a model around 2B parameters.",
    "Summarize our conversation so far in one short paragraph.",
    "Now switch topics: explain KV cache growth during a long chat, in a few sentences.",
    "How does quantization interact with the problem you just explained? Keep it brief.",
    "Earlier you named an engineering constraint. Does quantization help with that one too? A short answer is fine.",
    "Write a four-line rhyming poem about a phone getting warm while it thinks.",
    "In one sentence each, name three ways a chat app can shorten its context when the conversation gets long.",
    "Which of those three would you pick for a low-RAM device, and why? Two sentences.",
    "Summarize everything we have discussed in this whole conversation in one short paragraph.",
    "Ask me one good follow-up question about on-device AI, then answer it yourself in two sentences.",
]


def main():
    os.makedirs(OUT, exist_ok=True)
    for task, (text, budget) in PROMPTS.items():
        path = os.path.join(OUT, f"{task}.txt")
        data = text.encode("utf-8")
        with open(path, "wb") as fh:
            fh.write(data)
        sha = hashlib.sha256(data).hexdigest()
        print(f"{task}: {len(data)} bytes, budget {budget}, sha256 {sha[:16]}...")
    turns = "\n".join(ENDURANCE_TURNS) + "\n"
    with open(os.path.join(OUT, "endurance-chat.turns.txt"), "w") as fh:
        fh.write(turns)
    print(f"endurance-chat.turns: {len(ENDURANCE_TURNS)} prompts, "
          f"sha256 {hashlib.sha256(turns.encode()).hexdigest()[:16]}...")
    # budgets sidecar so drivers don't hardcode them
    with open(os.path.join(OUT, "budgets.tsv"), "w") as fh:
        for task, (_, budget) in PROMPTS.items():
            fh.write(f"{task}\t{budget}\n")
    # versions sidecar: the drivers stamp conditions.promptVersion from it
    with open(os.path.join(OUT, "versions.tsv"), "w") as fh:
        for task, version in VERSIONS.items():
            fh.write(f"{task}\t{version}\n")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
