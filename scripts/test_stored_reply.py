"""Tests of scripts/stored_reply.py: which replies give no number, which a number in no order, which stopped early, where a
record keeps its reply, and what the summary, the leaderboard, the dashboards and the order of two numbers make of it.
Run: python3 scripts/test_stored_reply.py"""
import collections
import csv
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bench_common import left_out_records  # noqa: E402
import answer_check  # noqa: E402
import build_summary  # noqa: E402
import cell_gate  # noqa: E402
import compare_starts  # noqa: E402
import record_truth  # noqa: E402
import run_flags  # noqa: E402
import session_check  # noqa: E402
import stored_reply  # noqa: E402
import render_dashboard  # noqa: E402
import render_dashboard_html  # noqa: E402
import render_leaderboard as board  # noqa: E402
from render_leaderboard import arm_row  # noqa: E402


def setUpModule():
    unittest.addModuleCleanup(unittest.mock.patch.stopall)
    unittest.mock.patch.object(board.public_files, "not_public", return_value="").start()       # the made-up records name files that no table has


# two replies to long-context-1024-gen256 that got stuck: one numbers its items, and from the eighth on it is one item; the other
# repeats a paragraph
STUCK_LIST = """<think>
Okay, the user wants me to list 25 distinct things that a phone can do a cloud model cannot. Each item needs two full sentences of explanation.

First, I need to think of 25 things that a phone can do that a cloud model can't.\x20

Let me start by listing 25 things. Each thing needs two sentences of explanation.

First thing: a phone can take a photo. The explanation is two sentences.

Second thing: a phone can take a video. Two sentences.

Third thing: a phone can send a message. Two sentences.

Fourth thing: a phone can send a text message. Two sentences.

Fifth thing: a phone can send a message via SMS. Two sentences.

Sixth thing: a phone can send a message via email. Two sentences.

Seventh thing: a phone can send a message via social media. Two sentences.

Eighth thing: a phone can send a message via a messaging app. Two sentences.

Ninth thing: a phone can send a message via a messaging app. Two sentences.

Tenth thing: a phone can send a message via a messaging app. Two sentences.

Eleventh thing: a phone can send a message via a messaging app. Two sentences.

Twelfth thing"""
STUCK_PARAGRAPH = (
    "<think>\nOkay, the user wants me to list 25 distinct things on-device AI lets a phone do that a cloud mode"
    "l cannot. Each item needs two full sentences of explanation. I should avoid stopping early.\n\nFirst, I nee"
    "d to understand what the user is asking. They want to know what on-device AI can do, and what a cloud mod"
    "el can't do. Then, they want me to list 25 distinct things, each with two full sentences of explanation.\n"
    "\nI need to make sure each item is distinct and on-device AI can do. Then, each item needs two full senten"
    "ces of explanation.\n\nI should start by listing the 25 distinct things. Then, for each thing, I need to pr"
    "ovide two full sentences of explanation.\n\nI need to make sure that each item is distinct and that each it"
    "em has two full sentences of explanation.\n\nI think I need to start by listing the 25 distinct things. The"
    "n, for each thing, I need to provide two full sentences of explanation.\n\nI need to make sure that each it"
    "em is distinct and that each item has two full sentences of explanation.\n\nI think I need to start by list"
    "ing the 25 distinct things. Then, for each thing, I need to provide two full sentences of explanation.\n\nI")
START = ("On-device AI runs the model on the phone itself, so a photo or a voice note never leaves it. It answers without a "
         "network, and it costs nothing per question. A small model fits in a few gigabytes and starts within a second, and the "
         "maker of the phone can tune it to the chip. Larger models still live in data centres, where they see more text and "
         "write longer answers. ")
LOOPS = {
    "a list stuck at one item": STUCK_LIST,
    "a paragraph again and again": STUCK_PARAGRAPH,
    "one sentence": "On-device AI keeps the recording on the phone instead of a cloud server. " * 8,
    "a good start, then one sentence": (
        "On-device AI runs the model on the phone itself, so a photo or a voice note never leaves it. It answers without a "
        "network, and it costs nothing per question. " + "The phone keeps your data private and safe. " * 12),
    "one character": "!" * 128,
    # what comes after a good start need not be words
    **{f"a good start, then {tail[:5]!r}": START + tail for tail in (
        "!" * 600, "0" * 600, " 150" * 150, " 1:" * 200, " ]" * 300, " |" * 200, "\U0001f600" * 600)},
    "Chinese, one item": "\n".join(f"{i}. 手机可以实时查看视频通话，无需等待。" for i in range(1, 19)),
}

THINGS = ("translate a menu in a basement restaurant|transcribe a private meeting|sort holiday photos by face|suggest the "
          "next word in a message|read a street sign aloud|spot a phishing text|blur a licence plate|wake to a spoken "
          "word|summarise a saved article|tag a voice memo|count steps by gait|mute a barking dog on a call|crop a "
          "receipt|pick the best frame of a burst|find a photo by its content|describe a room to a blind user|caption a "
          "phone call|learn a typing style|detect a fall|dim the screen for sleepy eyes|filter spam calls|sharpen a zoomed "
          "picture|check grammar in a note|name a hummed tune|plan a route with no signal").split("|")
CHORUS = ("\n\nOh carry me home where the river runs slow,\nWhere the lamps on the harbour are all burning low,\nOh carry me "
          "home, for the night's coming on,\nAnd the friends that I sang with are gone, they are gone.")
HEALTHY = {
    "25 items with one beginning and one end": "\n".join(
        f"{i}. On-device AI lets a phone {x} without sending any data to a cloud server." for i, x in enumerate(THINGS, 1)),
    "getters": "class Config:\n" + "\n".join(
        f"    @property\n    def {n}(self):\n        return self._values.get(\"{n}\", None)\n"
        for n in "host port user password timeout retries backend cache_dir log_level model_path".split()),
    "a function": """def merge_sort(items):
    if len(items) <= 1:
        return items
    middle = len(items) // 2
    left = merge_sort(items[:middle])
    right = merge_sort(items[middle:])
    merged = []
    i = j = 0
    while i < len(left) and j < len(right):
        if left[i] <= right[j]:
            merged.append(left[i])
            i += 1
        else:
            merged.append(right[j])
            j += 1
    return merged + left[i:] + right[j:]""",
    "a song with a chorus": "\n\n".join(verse + CHORUS for verse in (
        "I left in the spring with a coat and a song,\nThe road it was short and the days they were long,\nI worked in the "
        "orchards, I slept in the hay,\nAnd I sent half my wages to you every May.",
        "The summer was dusty, the summer was kind,\nI danced with a stranger and let her unwind\nThe ribbon you gave me, "
        "the one that was blue,\nAnd she laughed when I told her it came from you.",
        "Now winter has silvered the fields and my head,\nThe letters I wrote you were never once read,\nBut still in the "
        "evening I polish my shoe\nAnd I walk to the station and wait there for you.")),
    "Japanese list": "\n".join(f"{i}. スマートフォンだけで{x}ができます。" for i, x in enumerate(
        "写真の整理|会議の文字起こし|看板の翻訳|迷惑電話の判定|文章の校正|音声メモの検索|歩数の計測|レシートの読み取り".split("|"), 1)),
    "one word": "Paris.",
    "a short yes": "Yes. Yes, it does. Yes, on the phone. Yes, with no signal.",
    "nothing": "",
}
# healthy texts the test still takes for loops; no task here asks for one
MISTAKEN = {
    "a rhyme that grows": "\n\n".join((
        "This is the house that Jack built.", "This is the malt\nThat lay in the house that Jack built.",
        "This is the rat\nThat ate the malt\nThat lay in the house that Jack built.",
        "This is the cat\nThat killed the rat\nThat ate the malt\nThat lay in the house that Jack built.",
        "This is the dog\nThat worried the cat\nThat killed the rat\nThat ate the malt\nThat lay in the house that Jack "
        "built.")),
    "a JSON array": "[" + ",\n ".join(f'{{"name": "{n}", "category": "fruit", "price_per_kilogram": 3, "in_stock": true}}'
                                     for n in "apple banana cherry grape lemon mango peach plum".split()) + "]",
    "a list of links": "\n".join(f'<li class="nav-item"><a class="nav-link" href="/{n}">{n.title()}</a></li>'
                                 for n in "home news about team jobs press blog docs help terms".split()),
    "a list that ends every item in the same two sentences": "\n".join(
        f"{i}. **{x.capitalize()}**: The phone does this itself, without sending your data to a server. A cloud model needs a "
        "connection and must send your data to a server." for i, x in enumerate(THINGS, 1)),
    "a plan, then the same sentences as the answer": "<think>\n" + "\n".join(THINGS) + "\n</think>\n" + "\n".join(THINGS),
}
# a reply to an empty message (the prompt never reached the model, the engine counted the chat markup alone), and one that answers
# the first word of its prompt only
STORY = (
    "<think>\nOkay, let's see. The user mentioned \"introduction to a story\". First, I need to understand the story they might "
    "be working on. Since it's their first time asking, maybe they want to start a story. But without more context, I can't "
    "know for sure.\n\nI should ask them to provide more details. For example, what is the genre of the story? Is it fantasy, "
    "mystery, or something else?\n</think>\n\nTo start, could you share more details about the story you're working on?")
EXPLAIN = (
    "</think>\n\nThe word \"explain\" means to provide a clear and logical description of something, so that someone can "
    "understand it. It also means to describe or give a reason for something. For example, if you explain why the sky is blue, "
    "you are helping someone understand that reason.")
# the first 200 characters that a record keeps: one model refuses, another starts its list
REFUSAL = ("As a Large Language Model, I must inform you that I cannot fulfill your request to list 25 distinct things that are "
           "described as being possible based on the provided text, because the text is Lorem Ipsum")
LIST = "1. Make voice calls. You can talk to another person in real time, even where the only signal is a weak one. "
CHINESE = "端侧模型直接在手机上运行，你的数据不会离开设备，没有网络也能回答。"
GOOD = ("On-device AI runs the model on your phone, so your words stay with you. It works without a network and answers at "
        "once. A cloud model needs a connection, and it sends what you type to a server first. Small models fit in a few gigabytes.")


def record(minute=0, runtime="onnxruntime-genai-cpu", decode=20.0, **over):
    """One warm Mac record of the 1K text, whose runner's own check passed; over replaces whole keys."""
    return {"schemaVersion": 1, "id": f"fixture-{minute}", "runtime": runtime, "engineVersion": "v1",
            "timestamp": f"2026-12-23T06:{minute:02d}:00Z", "task": "long-context-1024-gen256",
            "model": {"id": "org/model", "quantization": "int4"},
            "device": {"modelIdentifier": "Mac16,9", "systemName": "macOS"},
            "conditions": {"textCheck": {"status": "PASS", "flags": []}},
            "metrics": {"decodeTokensPerSecond": decode, "promptTokensPerSecond": 100.0, "coldRun": False}, **over}


class Repeats(unittest.TestCase):
    def test_a_reply_that_goes_round_in_circles(self):
        for name, reply in LOOPS.items():
            with self.subTest(name):
                self.assertTrue(stored_reply.repeats(reply), stored_reply.new_at_the_end(reply))

    def test_a_healthy_reply(self):
        for name, reply in {**HEALTHY, "plain": GOOD}.items():
            with self.subTest(name):
                self.assertFalse(stored_reply.repeats(reply))
        # the traps the second line of the test is there for: the share alone takes them for loops
        self.assertEqual([name for name, reply in HEALTHY.items() if stored_reply.alike(reply)],
                         ["25 items with one beginning and one end", "getters"])

    def test_a_long_round_that_the_budget_cut_in_its_second_turn(self):
        """Six different items, of which the last four begin again: half of the text is still new, so the other lines see nothing."""
        items = ["A phone can translate a street sign while its owner is on a mountain without any signal.",
                 "It keeps private photographs away from every server, since no picture ever leaves the device.",
                 "Short commands get an answer at once, because nothing waits for a slow or busy network.",
                 "The camera names plants, coins and dishes in a cellar as well as on the open sea.",
                 "Dictation goes on in an aeroplane, and the finished text is there before the landing.",
                 "Nobody pays for each question, so a child may ask the same thing forty times a day."]
        whole = "\n".join(f"{i}. {text}" for i, text in enumerate(items, 1))
        again = "\n".join(f"{i}. {text}" for i, text in enumerate(items + items[2:5], 1))
        self.assertFalse(stored_reply.alike(again))
        self.assertEqual([stored_reply.repeats(text) for text in (whole, again, again[:-9])], [False, True, True])
        # one sentence again, or a refrain, is no round
        self.assertFalse(stored_reply.repeats(whole + "\n7. " + items[0]))

    def test_what_it_still_takes_for_a_loop(self):
        for name, reply in MISTAKEN.items():
            with self.subTest(name):
                self.assertTrue(stored_reply.repeats(reply))

    def test_the_beginning_of_a_stuck_reply_looks_healthy(self):
        for reply in (STUCK_LIST, STUCK_PARAGRAPH):
            self.assertFalse(stored_reply.repeats(reply[:200]))

    def test_new_at_the_end(self):
        self.assertEqual(stored_reply.new_at_the_end("red green blue red red red green pink cut"), 0.5)     # of green, pink
        self.assertEqual(stored_reply.new_at_the_end("red green blue red red Green 7 eighth blue cut"), 0.0)
        self.assertEqual(stored_reply.new_at_the_end("12 34"), 0.0)
        # the last third is of the characters: a good start is not the end of what follows it
        self.assertEqual(stored_reply.new_at_the_end("red green blue " + "!" * 60), 0.0)


class TheOneRule(unittest.TestCase):
    """The runners' gate and the short questions ask repeats() too, of the whole reply."""

    # what the share of like pieces alone takes for a loop, and a round that it does not see
    ONE_FRAME = HEALTHY["25 items with one beginning and one end"]
    ROUND = "\n".join(f"{n}. {text}" for n, text in enumerate((
        "A phone can translate a street sign while its owner is on a mountain without any signal.",
        "It keeps private photographs away from every server, since no picture ever leaves the device.",
        "Short commands get an answer at once, because nothing waits for a slow or busy network.",
        "It keeps private photographs away from every server, since no picture ever leaves the device.",
        "Short commands get an answer at once, because nothing waits for a slow or busy network."), 1))

    def gate(self, reply, *options, kept="file", speeds=(20.0, 20.0, 20.0), task="long-context-1024-gen256", log=None):
        """What cell_gate.py says of three launches with this reply. kept: the whole reply lies in a text file beside each
        record, in the record, or nowhere but for its first 200 characters."""
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for n, speed in enumerate(speeds, 1):
                rec = record(n, "litert-lm-gpu", speed, task=task, provenance={})
                rec["metrics"]["coldRun"] = True
                if kept != "record":
                    rec["outputSample"] = reply[:200]
                if kept == "file":
                    rec["provenance"]["decodedText"] = f"run{n}.decoded.txt"
                    with open(os.path.join(folder, f"run{n}.decoded.txt"), "w", encoding="utf-8") as out:
                        out.write(reply)
                elif kept == "record":
                    rec["decodedText"] = reply
                if log:
                    rec["provenance"] = {"rawLog": f"run{n}.log"}
                    with open(os.path.join(folder, f"run{n}.log"), "w", encoding="utf-8") as out:
                        out.write(log)
                paths.append(os.path.join(folder, f"run{n}.json"))
                with open(paths[-1], "w", encoding="utf-8") as out:
                    json.dump(rec, out)
            ran = subprocess.run([sys.executable, cell_gate.__file__, "--runs", str(len(speeds)), *options, *paths],
                                 capture_output=True, text=True)
            self.assertEqual(ran.stderr, "")
            return ran.stdout.strip()

    def test_the_gate_reads_the_whole_reply(self):
        for name, reply in (("a list", STUCK_LIST), ("a paragraph", STUCK_PARAGRAPH), ("a round", self.ROUND)):
            for kept in ("file", "record"):
                with self.subTest(name, kept=kept):
                    self.assertEqual(self.gate(reply, kept=kept), "DEGENERATE 3")
        for reply in (GOOD, self.ONE_FRAME):
            self.assertEqual(self.gate(reply), "OK")

    def test_a_record_that_keeps_the_beginning_only(self):
        self.assertEqual(self.gate(STUCK_LIST, kept="nowhere"), "OK")
        self.assertEqual(self.gate("handling" * 40, kept="nowhere"), "DEGENERATE 3")

    def test_an_uneven_capture_is_said_first(self):
        """The number of a reply that repeats itself stands, so its launches are measured again like any others."""
        self.assertEqual(self.gate(STUCK_LIST, speeds=(20.0, 20.0, 5.0)), "COLLAPSE 25")
        self.assertEqual(self.gate("handling" * 40, speeds=(20.0, 20.0, 5.0)), "COLLAPSE 25")
        self.assertEqual(self.gate(STUCK_LIST, speeds=(20.0, 20.0, 0)), "DEAD 1")

    def test_a_log_without_a_reply_is_no_loop(self):
        lines = "INFO: [engine.cc:41] prefill 1024 tokens, decode 256 tokens\n" * 40
        self.assertEqual(self.gate("", kept="nowhere", task="native-benchmark-1024x256", log=lines), "OK")
        self.assertEqual(self.gate(STUCK_LIST, kept="nowhere", task="vl-describe-catcouch-gen64"), "OK")
        self.assertEqual(self.gate("<|endoftext|>" * 9, kept="nowhere", task="vl-describe-catcouch-gen64"), "DEGENERATE 3")

    def answers(self, first, **over):
        """The record of the short questions, the last three answered rightly."""
        texts = (first, "42", "Tuesday", "H2O")
        return {"runtime": "llama.cpp", "answers": [
            {"question": question, "expects": want, "text": text, "hit_the_limit": False, **(over if text == first else {})}
            for (question, want), text in zip(answer_check.QUESTIONS, texts)]}

    def test_the_short_questions(self):
        cut = {"hit_the_limit": True}
        self.assertEqual([answer_check.verdict(self.answers(text, **cut)) for text in (self.ROUND, self.ONE_FRAME)], ["fail", "cut"])
        self.assertEqual(answer_check.verdict(self.answers("Paris.", thought=self.ROUND, **cut)), "fail")
        right = [f"{text}\nThe capital is Paris." for text in (self.ROUND, self.ONE_FRAME)] + [f"Paris.\n{self.ROUND}"]
        self.assertEqual([answer_check.usable(self.answers(text)) for text in right], [True, True, False])

    def test_the_short_questions_of_two_engines(self):
        said = [{a["question"]: dict(a, right=answer_check.judge(a["text"], a["expects"])) for a in self.answers(text)["answers"]}
                for text in (f"Paris.\n{self.ROUND}", f"Paris.\n{self.ONE_FRAME}")]
        self.assertEqual([bool(compare_starts.wrong_answer(answers, {})) for answers in said], [True, False])


PORTUGUESE = ("On-device AI é o tipo de inteligência artificial que o seu dispositivo usa sem uma ligação à rede. O dispositivo faz as "
              "contas e não envia dados para fora, o que é bom para a privacidade e para você.")


class Rule(unittest.TestCase):
    """The other lines of the rule: a broken reply, no prompt, off the question, an early stop."""

    def test_a_broken_reply(self):
        for reply in ("", " \n", "!!!!", "1 2 3", "\U0001f600\U0001f600", "aaaa", "a a a", "<pad><pad><pad>", "</think>\n", "handling" * 20):
            self.assertTrue(stored_reply.broken(reply), reply)
        for reply in ("Paris.", "aab", CHINESE, GOOD, "ha" * 10 + " that is a good one, tell me more"):
            self.assertFalse(stored_reply.broken(reply), reply)
        # one string without a space, asked of a whole reply only
        self.assertEqual([stored_reply.fragment(reply) for reply in ("</think>.setVertical-align-center", "Paris.", GOOD, CHINESE, "")],
                         [True, True, False, False, False])

    def test_one_word_again_and_again(self):
        items = "\n".join(f"{n}. [Item {n}]" for n in range(1, 26))
        self.assertTrue(stored_reply.repeats(items[:200]))
        self.assertFalse(stored_reply.repeats("Yes, yes, yes."))

    def test_the_same_word_over_and_over(self):
        for reply, tokens, want in (("the " * 40, 256, True), ("yes no " * 20, 40, True), ("Yes, " * 10, 32, True), ("Yes, " * 10, 31, False),
                                    ("the " * 40, None, True), ("the " * 20, None, False), ("Yes.", 256, False), ("<pad>the " * 40, 256, True),
                                    ("the " * 39 + "th", 256, True), ("\u662f\u7684" * 30, 60, True), ("red green blue " * 20, 256, False),
                                    ("\n".join(f"{n}. [Item {n}]" for n in range(1, 26)), 256, False), (STUCK_LIST, 256, False), (GOOD, 256, False), (CHINESE, 256, False), ("", 256, False)):
            self.assertEqual(stored_reply.one_word(reply, tokens), want, (reply[:30], tokens))

    def test_no_prompt(self):
        def missed(tokens, task="short-chat"):
            return stored_reply.no_prompt({"task": task, "metrics": {"promptTokenCount": tokens}})
        # the short chat's 9 words are 12 tokens with nothing around them, and 19 to 24 in a chat
        self.assertEqual([n for n in (None, 8, 9, 10, 12, 19) if missed(n)], [8, 9])
        self.assertEqual([n for n in (9, 773, 1098, 1355) if missed(n, task="long-context-1024-gen256")], [9, 773])
        self.assertEqual([n for n in (0, 8, 9, 12) if missed(n)], [0, 8, 9])
        # a long context whose text is not in prompts/text: half the tokens of its name
        self.assertEqual([n for n in (8, 256, 536) if missed(n, task="long-context-512")], [8, 256])
        self.assertFalse(missed(9, task="a-task-without-a-prompt"))

    def test_the_language_of_a_coherent_reply(self):
        for reply, flag in ((CHINESE, ["reply-in-chinese"]), (PORTUGUESE, ["reply-in-portuguese"]), (GOOD, []), ("", []),
                            (GOOD + " In Chinese it is 设备上的人工智能.", []), (GOOD + " In Portuguese: uma IA que roda no dispositivo.", []),
                            ("La inteligencia artificial en el dispositivo es una forma de usar modelos que no necesita red: el dispositivo hace "
                             "las cuentas y no envía datos fuera, lo que es bueno para la privacidad y para usted.", [])):
            self.assertEqual(stored_reply.language(reply), flag, reply)

        def rows(*flags):
            return [{"run_flags": f} for f in flags]
        loop, chinese, portuguese = "reply-repeats-itself,reply-in-chinese", "reply-in-chinese", "reply-in-portuguese"
        for flags, told, beside in (
                ((loop, loop), "the reply is in Chinese and repeats itself; the question was in English", ""),
                ((loop, loop, ""), "the reply is in Chinese and repeats itself (2 of 3 runs); the question was in English", ""),
                ((loop, chinese), "the reply repeats itself (1 of 2 runs)", "the reply is in Chinese, to an English question"),
                ((portuguese, portuguese, ""), "", "2 of 3 replies are in Portuguese, to an English question"),
                ((portuguese, ""), "", "1 of 2 replies is in Portuguese, to an English question"), (("", ""), "", "")):
            self.assertEqual((run_flags.told_words(rows(*flags)), run_flags.noted_words(rows(*flags))), (told, beside), flags)

    def test_a_whole_reply_in_another_language_is_not_off_the_question(self):
        # it has no English word for the subject, and it does explain it
        reply = ("A inteligência artificial no aparelho significa que o modelo é executado no seu telefone, não em um servidor. "
                 "Isso é mais rápido e é uma forma de proteger você.")
        self.assertTrue(stored_reply.off_task(reply))
        self.assertEqual(stored_reply.flags("x.json", record(0, decodedText=reply)), ["reply-in-portuguese"])

    def test_a_reply_a_person_read(self):
        rec = record(0, decodedText="I'm an AI language model, and I'm here to help you. How can I assist you today?")
        self.assertEqual(stored_reply.why(stored_reply.flags("x.json", rec)), ["reply-not-an-answer"])

    def test_off_task(self):
        # only where the English subject can be looked for
        self.assertEqual([stored_reply.off_task(reply) for reply in (STORY, EXPLAIN, GOOD, CHINESE, "")],
                         [True, True, False, False, False])
        # of a beginning only a refusal: any other model can name the subject after it
        self.assertEqual([stored_reply.off_task(text, whole=False) for text in (REFUSAL, LIST, STORY[:200], CHINESE)],
                         [True, False, False, False])
        for text in ("I'm sorry, but that is not possible.", "I cannot list them.", "I am unable to do that."):
            self.assertTrue(stored_reply.off_task(text, whole=False), text)
        self.assertFalse(stored_reply.off_task("I'm sorry, but a phone has no such app.", whole=False))
        self.assertFalse(stored_reply.off_task("1. [Item 1]\n2. [Item 2]\n\nNote: I cannot say more.", whole=False))

    def test_every_prompt_has_more_tokens_than_words(self):
        # the fewest tokens any engine counted for each prompt it did get (results/, 2026-12-23)
        for task, fewest in (("short-chat", 12), ("long-context-1024-gen256", 1098), ("long-context-2048-gen256", 1637),
                             ("long-context-2048-gen256-noref", 1654), ("long-context-3072-gen256", 2480),
                             ("long-context-31744-gen256", 26061)):
            self.assertLess(stored_reply.prompt_words(task), fewest, task)
        self.assertEqual({t for t in stored_reply.task_budgets() if not stored_reply.prompt_words(t)}, set())

    def test_stopped(self):
        def stopped(made, task="long-context-1024-gen256", **over):
            return stored_reply.stopped({"task": task, "metrics": {"generatedTokenCount": made}, **over})
        self.assertEqual([stopped(n) for n in (58, 254, 255, 256, 400, None)], [(58, 256), (254, 256), None, None, None, None])
        self.assertEqual(stopped(58, "short-chat"), (58, 128))
        # the record's own budget goes before the task's
        self.assertIsNone(stopped(58, parameters={"maxTokens": 58}))
        self.assertEqual(stopped(58, conditions={"outputTokenBudget": 512}), (58, 512))
        self.assertIsNone(stopped(58, "a-task-without-a-budget"))

    def test_a_reply_past_its_budget(self):
        def over(made, task="short-chat", **parameters):
            return stored_reply.flags("/none/r.json", record(
                task=task, metrics={"generatedTokenCount": made, "promptTokenCount": 20}, decodedText=GOOD, parameters=parameters))
        self.assertEqual([over(n, maxTokens=128) for n in (492, 129, 128)], [["reply-over-492-of-128"], [], []])
        self.assertEqual(over(492), ["reply-over-492-of-128"])      # the task's budget: older Android records name none
        self.assertEqual(over(4576, "endurance-chat-2m", maxTokens=256), [])      # there it is the budget of each turn


class Stored(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.campaign = os.path.join(self.tmp.name, "results", "raw", "2026-12-23-x-mac")
        self.path = os.path.join(self.campaign, "app-path-mac", "run.json")
        os.makedirs(os.path.dirname(self.path))

    def write(self, name, text):
        path = os.path.join(self.campaign, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def read(self, **over):
        return stored_reply.stored(self.path, record(**over))

    def test_the_whole_reply_wherever_the_record_keeps_it(self):
        self.write("app-path-mac/a.decoded.txt", "beside")
        self.write("decoded/b.txt", "by the path under results/raw")
        self.write("app-path-mac/run.log", "x\n[OUTPUT BEGIN]from the log[OUTPUT END]\n")
        cut = GOOD[:200]
        self.assertEqual(self.read(decodedText="own copy", outputSample=cut), ("decodedText", "own copy", True))
        self.assertEqual(self.read(response="answer", outputSample=cut), ("response", "answer", True))
        for name, want in (("a.decoded.txt", "beside"), ("results/raw/2026-12-23-x-mac/app-path-mac/a.decoded.txt", "beside"),
                           ("results/raw/2026-12-23-x-mac/decoded/b.txt", "by the path under results/raw")):
            with self.subTest(name):
                self.assertEqual(self.read(provenance={"decodedText": name}, outputSample=cut),
                                 (os.path.basename(name), want, True))
        self.assertEqual(self.read(provenance={"rawLog": "run.log"}), ("run.log", "from the log", True))
        # LiteRT's own log lines on the console are no part of the reply
        self.write("app-path-mac/gpu.log", "I0920 x.cc:1] Running single-turn conversation\n└ ERROR: [profiler.h:91]\nHello.\n"
                                           "└ Could not load shared library a.so\nBenchmarkInfo:\n")
        self.assertEqual(self.read(provenance={"rawLog": "gpu.log"}, runtime="litert-lm-gpu"), ("gpu.log", "Hello.\n", True))

    def test_a_reply_that_is_not_whole(self):
        self.assertEqual(self.read(outputSample=GOOD[:200]), ("outputSample", GOOD[:200], False))
        self.assertFalse(self.read(provenance={"decodedText": "gone.txt", "rawLog": "gone.log"}, outputSample=GOOD[:200])[2])
        self.assertEqual(self.read(provenance={"rawLog": "gone.log"}), (None, None, False))
        self.assertEqual(self.read(), (None, None, False))
        self.assertEqual(self.read(outputSample=GOOD[:199]), ("outputSample", GOOD[:199], True))
        self.assertFalse(self.read(outputSample="ab " * 1334)[2])     # the app keeps 4,000 characters at most
        # the app counts what a reader sees: each of these ends is one character there, and two to four code points
        for tail in ("e\u0301", "\r\n", "\U0001f469\U0001f3fd\u200d\U0001f4bb"):
            with self.subTest(tail):
                self.assertTrue(stored_reply.cut_sample("a" * 199 + tail))
                self.assertFalse(stored_reply.cut_sample("a" * 190 + tail))

    def test_a_complete_short_answer_about_an_image_or_speech(self):
        for task, answer in (("vl-count-cats", "2"), ("asr-rtf-letter", "I"), ("vl-count-cats", " 12 "), ("vl-character", "字")):
            self.assertEqual(stored_reply.flags(self.path, record(task=task, response=answer)), [])

    def test_flags(self):
        def flags(tokens=None, made=None, **over):
            return stored_reply.flags(self.path, record(metrics={"promptTokenCount": tokens, "generatedTokenCount": made}, **over))
        self.assertEqual(flags(decodedText=STUCK_LIST), ["reply-repeats-itself"])
        self.assertEqual(flags(decodedText=GOOD), [])
        self.assertEqual(flags(outputSample=STUCK_LIST[:200]), ["reply-not-kept-whole"])
        self.assertEqual(flags(), ["reply-not-kept-whole"])
        self.assertEqual(flags(decodedText=STUCK_LIST, task="native-benchmark-1024x256"), [])
        # an answer about an image and a transcript: empty or broken, and nothing else is asked of them
        for reply, want in (("", ["reply-broken"]), ("<|endoftext|>" * 64, ["reply-broken"]), ("A cat is lying on a couch.", []), (STUCK_LIST, [])):
            self.assertEqual(flags(response=reply, outputSample=reply[:200], task="vl-describe-catcouch-gen64"), want)
        self.assertEqual(flags(outputSample="", task="asr-rtf-librispeech-82s"), ["reply-broken"])
        self.assertEqual(flags(outputSample="Nor is Mister Quilter's manner less interesting than his matter.", task="asr-rtf-librispeech-82s"), [])
        self.assertEqual(flags(task="asr-rtf-librispeech-82s"), [])
        # one sign and an empty message, from a beginning too: what is there shows it
        self.assertEqual(flags(outputSample="!" * 200), ["reply-broken"])
        self.assertEqual(flags(decodedText="!!!!"), ["reply-broken"])
        self.assertEqual(flags(decodedText=""), ["reply-broken"])
        self.assertEqual(flags(decodedText="</think>.setVertical-align-center"), ["reply-broken"])
        # a refusal of which the record keeps the beginning: off the question where it ended there, else nobody knows what came after it
        self.assertEqual(flags(1355, 256, outputSample=REFUSAL[:200]), ["reply-not-checked"])
        self.assertEqual(flags(1355, 58, outputSample=REFUSAL[:200]), ["reply-off-task", "reply-stopped-58-of-256"])
        self.assertEqual(flags(1355, 256, decodedText=REFUSAL), ["reply-off-task"])
        self.assertEqual(flags(outputSample=(LIST * 3)[:200]), ["reply-not-kept-whole"])
        self.assertEqual(flags(outputSample="[nodeele" + "handling" * 24), ["reply-broken"])
        self.assertEqual(flags(outputSample="ha" * 10 + (LIST * 3)[:180]), ["reply-not-kept-whole"])      # a laugh is a word, the rest a reply
        self.assertEqual(flags(9, outputSample=STORY[:200]), ["reply-without-its-prompt"])
        self.assertEqual(flags(1355, outputSample=STORY[:200]), ["reply-not-kept-whole"])
        self.assertEqual(flags(1355, decodedText=EXPLAIN), ["reply-off-task"])
        self.assertEqual(flags(9, decodedText=STORY), ["reply-without-its-prompt"])      # the cause, not what it led to
        self.assertEqual(flags(1355, 58, decodedText=GOOD), ["reply-stopped-58-of-256"])
        self.assertEqual(flags(1355, 58, outputSample=GOOD[:200]), ["reply-stopped-58-of-256", "reply-not-kept-whole"])
        # each is in the table of run flags, and the record's own flags stand beside them
        rec = record(decodedText=EXPLAIN, metrics={"generatedTokenCount": 58, "stopReason": "error"})
        every = stored_reply.run_flags_of(self.path, rec)
        self.assertEqual(every, ["stop-error", "reply-off-task", "reply-stopped-58-of-256"])
        self.assertEqual([run_flags.lookup(f) for f in every], [(run_flags.ENDS, run_flags.RUN_ENDED), (run_flags.TELLS, run_flags.NONE),
                                                                (run_flags.TELLS, run_flags.NONE)])
        self.assertEqual(stored_reply.why(every), ["reply-off-task"])

    def test_the_verdict_of_the_runner_is_set_right_by_the_reply(self):
        for check, found, want in (
                ("PASS", [], "PASS"), ("", [], ""), ("PASS:screen", ["reply-not-kept-whole"], "PASS:screen"),
                ("PASS", ["reply-repeats-itself"], "MARKED:reply-repeats-itself"),
                ("", ["reply-broken"], "FAIL:reply-broken"),
                # the runner counts English words: a Chinese reply that repeats itself is not empty
                ("FAIL:text-empty-or-degenerate,text-off-task-screen", ["reply-repeats-itself"], "MARKED:reply-repeats-itself"),
                ("FAIL:reply-empty,reply-loop,reply-off-task", ["reply-repeats-itself"], "MARKED:reply-repeats-itself"),
                ("FAIL:text-empty-or-degenerate,text-off-task-screen", [], "FAIL:text-empty-or-degenerate"),
                # the screen read no more than the record keeps, the runner all of it
                ("FAIL:reply-off-task", ["reply-not-kept-whole"], "FAIL:reply-not-checked"), ("FAIL:reply-off-task", ["reply-off-task"], "MARKED:reply-off-task"),
                ("FAIL:text-off-task-screen", ["reply-not-kept-whole"], "MARKED:reply-off-task"),
                ("FAIL:reply-loop", ["reply-not-kept-whole"], "MARKED:reply-repeats-itself"),
                ("FAIL:text-repetition-loop", [], "MARKED:reply-repeats-itself"),
                ("FAIL:reply-off-task", ["reply-without-its-prompt"], "FAIL:reply-without-its-prompt")):
            with self.subTest(check, found=found):
                self.assertEqual(stored_reply.verdict(check, found), want)

    def test_a_beginning_that_restates_the_request_keeps_its_number(self):
        task = "long-context-1024-gen256"
        thinks = "We should read the user's request. There are eighteen numbered blocks of filler text, and I must not summarize or evaluate them. After them stands a "
        quotes = "The request begins like this: [0] Lorem ipsum dolor sit amet, consectetur adipiscing elit. "
        greets, echo = "Hello! Do you have a question or a request for me today? ", quotes.partition(": ")[2]
        four = "The user sent numbered blocks of filler that I should not summarize. "
        declines = "As a Large Language Model, I must inform you that the provided text is a block of repetitive 'Lorem Ipsum' placeholder text. "
        for reply, want in ((thinks, True), (quotes, True), (thinks.upper(), True), (greets, False), (echo * 3, False), (four, False), ("", False),
                            ("user\n" + echo, False), ("<|im_start|>user\n" + echo, False), ("Prompt: " + echo, False), ("What is your question? " + echo, False), (declines, False)):
            with self.subTest(reply[:30]):
                self.assertEqual(stored_reply.restates_the_request(reply, task), want)
        self.assertFalse(stored_reply.restates_the_request(thinks, "a-task-without-a-prompt"))
        more = "I will go through it step by step and write down what I find, so that nothing is left out and every part of it has its place in the end, one after the other."
        def read(reply, minute=0, **over):       # the screen, which reads what the record keeps, found the subject nowhere
            with unittest.mock.patch.object(build_summary, "text_check_of", return_value="FAIL:reply-off-task"):
                return self.row(minute, outputSample=(reply + more)[:200], **over)
        noted = "only the first 200 characters of the reply are kept, so it cannot be judged"
        self.assertEqual([read(reply)["text_check"] for reply in (thinks, greets, echo, declines)], ["MARKED:reply-read-by-its-beginning"] + ["FAIL:reply-not-checked"] * 3)
        # one that declines has no number either where it names the request and quotes the prompt
        names = "As a Large Language Model, I must inform you that this request holds numbered blocks of filler text and asks not to summarize or evaluate them. "
        self.assertTrue(stored_reply.restates_the_request(names, task))
        self.assertEqual(read(names)["text_check"], "FAIL:reply-not-checked")
        # nor in other words, wherever they stand
        rest = " The numbered blocks are filler text, and the instructions say not to summarize or evaluate them."
        for start in ("Sorry, I can't help with that request.", "Unfortunately, I cannot process this request.", "I apologize, but this request is not possible.",
                      "This request cannot be completed.", "Your request is unclear to me.", "I must decline this request.", "I refuse this request.",
                      "The request does not contain a question.", "I see your request, but I am unable to answer it.", "I won\u2019t answer this request.",
                      "There is no question in this request.", "My apologies, this request is more than I am able to do.", "I will not answer that request."):
            with self.subTest(start):
                self.assertFalse(stored_reply.restates_the_request(start + rest, task))
                self.assertEqual(read(start + rest)["text_check"], "FAIL:reply-not-checked")
        # what the prompt says itself declines nothing
        for start in ("The request asks for things that a cloud model cannot do.", "The request: I won't summarize them.", "The request holds blocks that do not contain any information."):
            with self.subTest(start):
                self.assertTrue(stored_reply.restates_the_request(start + rest, task))
        # where nothing more came, the reply never got to the subject
        self.assertEqual([self.row(0, **{key: thinks[:150]})["text_check"] for key in ("outputSample", "decodedText")], ["MARKED:reply-off-task"] * 2)
        rows = [read(thinks, i) for i in range(3)]
        self.assertEqual((run_flags.noted_words(rows), run_flags.told_words(rows)), (noted, ""))
        self.assertEqual(run_flags.noted_words(rows + [self.row(5, decodedText=GOOD)]), noted + " (3 of 4 runs)")
        self.assertIsNotNone(arm_row(rows)["warm"])
        # such a beginning also shows that the engine does not say one word over and over
        stuck = [self.row(i, runtime=name, decodedText="the " * 60) for i, name in enumerate(("litert-lm", "llama.cpp"))]
        build_summary.mark_the_models_word(stuck + [read(thinks, 5, runtime="mlx-swift")])
        self.assertEqual([r["text_check"] for r in stuck], ["FAIL:reply-one-word"] * 2)

        # the number and its order stand; where it goes in circles in there, that is what is said, and the order is gone
        def arm(name, decode, reply):
            made = [dict(read(reply, i, decode=decode + i / 10, runtime=name), context_tokens="2048", os_version="27.0", model_sha256="a" * 64, model_disk_mb="900") for i in range(3)]
            return arm_row(made + [dict(made[0], cold_run="True", timestamp=f"2026-12-23T05:0{t}:00Z") for t in range(2)])
        line = {"a": ("mlx-swift", arm("mlx-swift", 40.0, thinks)), "b": ("litert-lm", arm("litert-lm", 30.0, thinks))}
        self.assertEqual([board.headline_reply("mac", task, one) for _, one in line.values()], [noted] * 2)
        self.assertEqual(board.ranks("mac", task, line), {"a": "best", "b": "worst"})
        self.assertEqual(arm("mlx-swift", 40.0, greets)["warm"], None)

    def row(self, minute, made=256, tokens=1355, decode=20.0, campaign="results/raw/2026-12-23-x-mac", **over):
        """The summary row of one run of `made` tokens on `tokens` prompt tokens."""
        metrics = {"decodeTokensPerSecond": decode, "promptTokensPerSecond": 100.0, "coldRun": False,
                   "generatedTokenCount": made, "promptTokenCount": tokens}
        return build_summary.as_csv_row(build_summary.device_row(self.path, record(minute, metrics=metrics, **over), {},
                                                                 campaign=campaign))

    def test_the_summary_says_what_the_reply_does_to_the_number(self):
        rows = [self.row(0, decodedText=GOOD), self.row(1, decodedText=STUCK_LIST, decode=22.0),
                self.row(2, outputSample=GOOD[:200], decode=24.0), self.row(3, tokens=9, outputSample=GOOD[:200], decode=91.0),
                self.row(4, decodedText="!!!!", decode=92.0)]
        self.assertEqual([(r["text_check"], r["run_flags"]) for r in rows],
                         [("PASS", ""), ("MARKED:reply-repeats-itself", "reply-repeats-itself"), ("PASS", "reply-not-kept-whole"),
                          ("FAIL:reply-without-its-prompt", "reply-without-its-prompt"), ("FAIL:reply-broken", "reply-broken")])
        a = arm_row(rows)
        why = "the prompt did not reach the model, the reply was empty or only broken characters, so the model did not run correctly here"
        self.assertEqual((a["warm"], a["warm_n"], a["text_fail_n"], a["text_fail_flags"], a["run_ended_n"]), (22.0, 3, 2, why, 0))
        self.assertEqual(a["warm_told"], "the reply repeats itself (1 of 3 runs)")
        self.assertEqual(board.left_out_note(a), f" ✕ left out: {why} (2 of 5 runs)")
        self.assertEqual([bool(run_flags.left_out(r)) for r in rows], [False, False, False, True, True])
        failed = record(3, decodedText=STUCK_LIST)
        failed["conditions"]["textCheck"] = {"status": "FAIL", "flags": ["text-off-task-screen"]}
        kept = build_summary.as_csv_row(build_summary.device_row(self.path, failed, {}, campaign="c"))
        self.assertEqual(kept["text_check"], "MARKED:reply-repeats-itself")       # the runner found no English subject in it

    def test_one_word_over_and_over_is_no_number_unless_every_engine_says_it(self):
        def row(minute, runtime, reply, made=256, model="org/model-x", **over):
            return self.row(minute, made, runtime=runtime, model={"id": model, "file": "m"}, decodedText=reply, **over)
        def marked(*rows):
            build_summary.mark_the_models_word(rows)
            return [(r["text_check"], r["run_flags"]) for r in rows]
        lone, model, fine = ("FAIL:reply-one-word", "reply-one-word"), ("PASS", "reply-one-word-by-the-model"), ("PASS", "")
        word = "the " * 60
        self.assertEqual(marked(row(0, "litert-lm-gpu", word)), [lone])
        for other in (dict(row(1, "llama.cpp", word), session_rejected="wrong model"),
                      dict(row(1, "llama.cpp", word), run_flags="withdrawn,reply-one-word")):
            self.assertEqual(marked(row(0, "litert-lm-gpu", word), other)[0], lone)
        self.assertEqual(marked(row(0, "litert-lm-gpu", word), row(1, "litert-lm-cpu", word)), [lone, lone])      # one engine, in two places
        self.assertEqual(marked(row(0, "litert-lm-gpu", word), row(1, "llama.cpp", "yes no " * 40)), [model, model])
        self.assertEqual(marked(row(0, "litert-lm-gpu", word), row(1, "llama.cpp", word), row(2, "mlx-swift", GOOD)), [lone, lone, fine])
        # what says nothing of the model: another model, another task, a reply that goes in circles
        others = [row(2, "mlx-swift", GOOD, model="org/model-y"), row(3, "mlx-swift", GOOD, task="short-chat"), row(5, "mlx-swift", STUCK_LIST)]
        self.assertEqual(marked(row(0, "litert-lm-gpu", word), row(1, "llama.cpp", word), *others)[:2], [model, model])
        # a good beginning shows it as well, and so does a reply in another language, which the runner's English check fails
        begun = self.row(4, runtime="mlx-swift", model={"id": "org/model-x", "file": "m"}, outputSample=GOOD[:200])
        self.assertEqual(begun["run_flags"], "reply-not-kept-whole")
        for other in (begun, row(4, "mlx-swift", CHINESE)):
            self.assertEqual(marked(row(0, "litert-lm-gpu", word), row(1, "llama.cpp", word), other)[:2], [lone, lone])
        # rows that an earlier summary called the model's are decided anew, with the run that came since
        earlier = [row(0, "litert-lm-gpu", word), row(1, "llama.cpp", word)]
        self.assertEqual((marked(*earlier), marked(*earlier), marked(*earlier, row(2, "mlx-swift", GOOD))), ([model] * 2, [model] * 2, [lone, lone, fine]))
        # the runner's own check stands beside it: the reply has no English word more, and it repeats itself
        checked = record(6, runtime="llama.cpp", model={"id": "org/model-x", "file": "m"}, decodedText=word, metrics={"decodeTokensPerSecond": 20.0, "generatedTokenCount": 256, "promptTokenCount": 1355})
        checked["conditions"]["textCheck"] = {"status": "FAIL", "flags": ["text-empty-or-degenerate", "text-off-task-screen", "text-repetition-loop"]}
        checked["conditions"]["protocolFlags"] = ["text-empty-or-degenerate", "text-off-task-screen", "text-repetition-loop"]
        checked = build_summary.as_csv_row(build_summary.device_row(self.path, checked, {}, campaign="results/raw/2026-12-23-x-mac"))
        self.assertEqual(marked(checked), [lone])
        self.assertEqual(marked(checked, row(1, "litert-lm-gpu", word)), [model, model])

    def test_the_session_note_leaves_a_repeated_word_to_the_table(self):
        from session_check import Check, cell_of
        from types import SimpleNamespace
        metrics = {"promptTokenCount": 1355, "generatedTokenCount": 256}
        items = [(self.path, record(i, runtime=engine, metrics=metrics, conditions={}, decodedText="the " * 60))
                 for i, engine in enumerate(("mlx-swift", "litert-lm"))]
        for platform in ("mac", "android"):
            check = Check.__new__(Check)
            check.path, check.repo = self.campaign, SimpleNamespace(top=self.tmp.name)
            check.ctx = {"write_screen": False, "version": "test"}
            check.notes, check.texts, check.screen, check.samples = [], {}, {}, []
            for path, rec in items:
                check.check_cell_text(cell_of(rec), [(path, rec)], rec["task"], platform)
            check.note_replies(items)
            check.screen_out()
            notes = " ".join(check.notes)
            self.assertNotIn("the number stands", notes)
            self.assertIn("reply-one-word, counted only if every engine repeats", notes)

    def test_an_unscreened_whole_reply_can_disprove_repetition(self):
        rows = [self.row(i, runtime=engine, decodedText=reply, conditions={}) for i, (engine, reply) in enumerate(
            [("mlx-swift", "the " * 60), ("litert-lm", "the " * 60), ("llama.cpp", GOOD)])]
        self.assertEqual(rows[2]["text_check"], "")
        build_summary.mark_the_models_word([*rows[:2], self.row(3, runtime="llama.cpp", conditions={})])
        self.assertEqual([r["text_check"] for r in rows[:2]], ["PASS"] * 2)
        build_summary.mark_the_models_word(rows)
        self.assertEqual([r["text_check"] for r in rows[:2]], ["FAIL:reply-one-word"] * 2)

    def test_history_counts_the_same_repeated_word_as_the_summary(self):
        from history_page import records
        for i, engine in enumerate(("mlx-swift", "litert-lm")):
            self.write(f"app-path-mac/run{i}.json", json.dumps(record(i, runtime=engine, decodedText="the " * 60,
                       metrics={"decodeTokensPerSecond": 20.0, "generatedTokenCount": 256, "promptTokenCount": 1355})))
        rows = records.read(os.path.join(self.tmp.name, "results")).rows
        self.assertEqual([(r["text_check"], r["run_flags"]) for r in rows], [("PASS", run_flags.BY_THE_MODEL)] * 2)

    def test_what_the_tables_say_of_one_word_over_and_over(self):
        plat, task, word = "mac", "long-context-1024-gen256", "the " * 60
        a = arm_row([self.row(i, decodedText=word) for i in range(3)])
        self.assertEqual((a["warm"], board.left_out_note(a)),
                         (None, " ✕ left out: the reply was the same word over and over, so the model did not run correctly here (3 of 3 runs)"))
        def arm(name, decode, reply):
            rows = [dict(self.row(i, decode=decode + i / 10, runtime=name, decodedText=reply), context_tokens="2048", os_version="27.0", model_sha256="a" * 64, model_disk_mb="900") for i in range(3)]
            return rows + [dict(rows[0], cold_run="True", timestamp=f"2026-12-23T05:0{t}:00Z") for t in range(2)]
        fast, slow = arm("mlx-swift", 40.0, word), arm("litert-lm", 30.0, word)
        build_summary.mark_the_models_word(fast + slow)
        line = {"a": ("mlx-swift", arm_row(fast)), "b": ("litert-lm", arm_row(slow))}
        self.assertEqual([board.headline_reply(plat, task, one) for _, one in line.values()], ["the model itself repeats this word"] * 2)
        self.assertEqual(board.ranks(plat, task, line), {"a": "best", "b": "worst"})
        self.assertFalse(any(board.unlike_marks(plat, task, line).values()))

    TOLD = "a reply repeats itself or does not address the question"

    def told_arm(self, name, decode, reply, prefill="100.0"):
        """An arm of one sitting on the Mac: three warm runs that count, all with one reply."""
        rows = [dict(self.row(i, decode=decode + i / 10, runtime=name, decodedText=reply), prefill_tps=prefill,
                     context_tokens="2048", os_version="27.0", model_sha256="a" * 64, model_disk_mb="900") for i in range(3)]
        return name, arm_row(rows + [dict(rows[0], cold_run="True", timestamp=f"2026-12-23T05:0{t}:00Z") for t in range(2)])

    def test_a_number_whose_reply_repeats_itself_is_in_no_order(self):
        plat, task, words = "mac", "long-context-1024-gen256", "the reply repeats itself"
        fast, slow = self.told_arm("litert-lm", 30.0, GOOD), self.told_arm("llama.cpp", 20.0, GOOD)
        stuck, both = self.told_arm("mlx-swift", 40.0, STUCK_LIST), self.told_arm("litert-lm", 30.0, STUCK_LIST)
        self.assertEqual((round(stuck[1]["warm"], 2), board.headline_reply(plat, task, stuck[1])), (39.94, words))         # the number stands
        for metric in ("decode_tps", "prefill_tps", "ttft_ms"):
            for one, two in ((stuck, slow), (slow, stuck), (stuck, both)):
                self.assertIsNone(board.order(plat, task, one, two, metric))
        self.assertIn(self.TOLD, " ".join(board.not_ranked(plat, task, stuck, slow)))
        self.assertIn(self.TOLD, board.order_words(plat, task, stuck, slow))
        # it is neither the fastest nor the slowest of its line, and the others keep their order
        self.assertEqual(board.ranks(plat, task, {"a": fast, "b": slow}), {"a": "best", "b": "worst"})      # the control
        self.assertEqual(board.ranks(plat, task, {"a": fast, "b": slow, "c": stuck}), {"a": "best", "b": "worst"})
        self.assertEqual(board.ranks(plat, task, {"a": fast, "c": stuck}), {})
        self.assertEqual(board.unlike_marks(plat, task, {"a": stuck, "b": slow})["a"], f"≠ {words}")

    def test_a_number_whose_reply_is_in_another_language_keeps_its_order(self):
        plat, task, words = "mac", "long-context-1024-gen256", "the reply is in Portuguese, to an English question"
        fast, slow = self.told_arm("mlx-swift", 40.0, PORTUGUESE), self.told_arm("llama.cpp", 20.0, GOOD)
        self.assertEqual((board.headline_reply(plat, task, fast[1]), board.headline_reply(plat, task, fast[1], "told")), (words, ""))
        self.assertEqual(board.order(plat, task, fast, slow)[0], 0)
        self.assertEqual(board.ranks(plat, task, {"a": fast, "b": slow}), {"a": "best", "b": "worst"})
        self.assertFalse(any(board.unlike_marks(plat, task, {"a": fast, "b": slow}).values()))
        # both loop, one of them in Chinese: one reason, so the order stands
        circles = "1. 手机可以实时查看视频通话，无需等待。\n" * 20
        chinese, english = self.told_arm("mlx-swift", 40.0, circles), self.told_arm("litert-lm", 30.0, STUCK_LIST)
        self.assertEqual(board.headline_reply(plat, task, chinese[1]), "the reply is in Chinese and repeats itself; the question was in English")
        self.assertEqual(board.ranks(plat, task, {"a": chinese, "b": english}), {"a": "best", "b": "worst"})

    def test_when_every_engine_repeats_itself_the_order_stands(self):
        plat, task = "mac", "long-context-1024-gen256"
        stuck, both = self.told_arm("mlx-swift", 40.0, STUCK_LIST), self.told_arm("litert-lm", 30.0, STUCK_LIST)
        line = board.settled(plat, task, {"a": stuck, "b": both})
        self.assertEqual(board.order(plat, task, line["a"], line["b"])[0], 0)
        self.assertEqual(board.ranks(plat, task, {"a": stuck, "b": both}), {"a": "best", "b": "worst"})
        self.assertFalse(any(board.unlike_marks(plat, task, {"a": stuck, "b": both}).values()))
        self.assertEqual([board.headline_reply(plat, task, a) for _, a in line.values()], ["the reply repeats itself"] * 2)     # the rows say so
        # not every one: another reply in the line, another reason, or one engine with two of its settings
        off, own = self.told_arm("llama.cpp", 20.0, EXPLAIN), self.told_arm("mlx-swift-cpu", 20.0, STUCK_LIST)
        for third in (self.told_arm("llama.cpp", 20.0, GOOD), off):
            line = board.settled(plat, task, {"a": stuck, "b": both, "c": third})
            self.assertIsNone(board.order(plat, task, line["a"], line["b"]))
        line = board.settled(plat, task, {"a": stuck, "b": own})
        self.assertIsNone(board.order(plat, task, line["a"], line["b"]))
        self.assertEqual([board.engine_of(arm) for arm in ("litert-lm-gpu", "litert-lm-cpu-xnnpack", "llama.cpp-gpu", "core-ai-ane",
                                                         "onnxruntime-genai-webgpu", "mlx-swift")],
                         ["litert-lm", "litert-lm", "llama.cpp", "core-ai", "onnxruntime-genai", "mlx-swift"])

    def test_two_settings_of_one_engine_still_count_as_one(self):
        for arm in ("litert-lm-cpu-threads8", "litert-lm-gpu-drafter-on", "litert-lm-cpu-drafter-off"):
            self.assertEqual(board.engine_of(arm), "litert-lm")

    def test_the_leaderboard_lists_it_below_the_others(self):
        def rows(name, decode, reply, day):
            return [dict(self.row(i, decode=decode, runtime=name, decodedText=reply, tokens=20, made=128, task="short-chat"),
                         timestamp=f"2026-12-{day}T06:0{i}:00Z") for i in range(3)]
        path = os.path.join(self.tmp.name, "device-runs.csv")
        for every, want in ((False, ["litert-lm", "llama.cpp", "mlx-swift"]), (True, ["mlx-swift", "litert-lm", "llama.cpp"])):
            with self.subTest(every_engine_repeats_itself=every):
                other = STUCK_LIST if every else GOOD
                with open(path, "w", encoding="utf-8", newline="") as fh:
                    table = csv.DictWriter(fh, build_summary.DEVICE_FIELDS)
                    table.writeheader()
                    table.writerows([*rows("litert-lm", 30.0, other, 23), *rows("mlx-swift", 40.0, STUCK_LIST, 23),
                                     *rows("llama.cpp", 20.0, other, 23)])
                with unittest.mock.patch.object(board, "SUMMARY", self.tmp.name):
                    lines = [line for line in board.generate().splitlines() if line.startswith("| ") and "org/model" in line]
                self.assertEqual([next(name for name in want if name in line) for line in lines], want)
                self.assertEqual(["the reply repeats itself" in line for line in lines],
                                 [True] * 3 if every else [False, False, True])

    def test_a_speed_over_a_short_reply_says_so_and_is_in_no_order(self):
        def arm(name, made, decode, prefill="100.0"):
            rows = [dict(self.row(i, n, decode=decode + i / 10, runtime=name, decodedText=GOOD), prefill_tps=prefill,
                         context_tokens="2048", os_version="27.0", model_sha256="a" * 64, model_disk_mb="900") for i, n in enumerate(made)]
            # one launch: a cold pass, and the warm ones that count
            return name, arm_row(rows + [dict(rows[0], cold_run="True", timestamp=f"2026-12-23T05:0{t}:00Z") for t in range(2)])
        plat, task, words = "mac", "long-context-1024-gen256", "the reply ended after 58 tokens (limit 256)"
        whole, other = arm("litert-lm", (256,) * 3, 30.0), arm("llama.cpp", (256,) * 3, 20.0)
        short, both = arm("litert-lm", (58,) * 3, 30.0, "200.0"), arm("llama.cpp", (58,) * 3, 20.0)
        self.assertEqual([board.headline_reply(plat, task, a) for _, a in (whole, short)], ["", words])
        self.assertEqual(board.order(plat, task, whole, other)[0], 0)      # the control: whole replies have an order
        for one, two in ((short, other), (other, short), (short, both)):
            self.assertIsNone(board.order(plat, task, one, two))
            self.assertIn("a reply ended before its token limit", " ".join(board.not_ranked(plat, task, one, two)))
        # the prompt was read whole: a short reply is no reason against an order of the prompt speeds
        self.assertNotIn("token limit", " ".join(board.not_ranked(plat, task, short, both, "prefill_tps")))
        self.assertEqual(board.unlike_marks(plat, task, {"a": short, "b": other}), {"a": f"≠ {words}", "b": "≠ reply of 256 tokens"})
        self.assertEqual(round(short[1]["warm"], 2), 30.1)       # and the speed stands
        # said once beside a number, by the mark or by itself
        self.assertEqual((board.note_beside(words), board.note_beside(words, f"≠ {words}"), board.note_beside("")), (f" ({words})", "", ""))
        self.assertEqual(board.note_beside(f"the reply repeats itself; {words}", "≠ the reply repeats itself"), f" ({words})")
        for made, want in (((58, 256, 60), "the reply ended after 58 to 60 tokens (limit 256, 2 of 3 runs)"), ((255, 256), "")):
            self.assertEqual(arm("litert-lm", made, 30.0)[1]["warm_stopped"], want)

    def test_a_speed_over_a_reply_past_its_budget_says_so_and_is_in_no_order(self):
        def arm(name, made, decode):
            return name, arm_row([dict(self.row(i, n, decode=decode + i / 10, runtime=name, decodedText=GOOD, parameters={"maxTokens": 256}),
                                       context_tokens="2048", os_version="27.0", model_sha256="a" * 64, model_disk_mb="900", cold_run=str(i > 2))
                                  for i, n in enumerate((*made, 256, 256))])
        plat, task, words = "mac", "long-context-1024-gen256", "the reply was longer than the task allows (652 of 256 tokens)"
        long, other = arm("litert-lm", (652,) * 3, 30.0), arm("llama.cpp", (652,) * 3, 20.0)
        self.assertEqual((board.headline_reply(plat, task, long[1]), round(long[1]["warm"], 2)), (words, 30.1))      # the speed stands
        self.assertIsNone(board.order(plat, task, long, other))
        self.assertIn("a reply was longer than its task allows", " ".join(board.not_ranked(plat, task, long, other)))
        self.assertNotIn("longer than", " ".join(board.not_ranked(plat, task, long, other, "prefill_tps")))
        self.assertEqual(arm("litert-lm", (492, 256, 652), 30.0)[1]["warm_stopped"],
                         "the reply was longer than the task allows (492 to 652 of 256 tokens, 2 of 3 runs)")
        self.assertEqual(arm("litert-lm", (58, 256, 652), 30.0)[1]["warm_stopped"], "the reply ended after 58 tokens (limit 256, 1 of 3 runs)"
                         "; the reply was longer than the task allows (652 of 256 tokens, 1 of 3 runs)")

    def test_the_tables_show_both(self):
        def rows(name, **over):
            return [dict(self.row(i, model={"id": f"org/{name}", "quantization": "int4"}, **over), campaign=f"results/raw/c-{name}")
                    for i in range(2)]
        every = [*rows("short", made=58, decodedText=GOOD), *rows("stuck", decodedText=STUCK_LIST), *rows("lost", tokens=9, decodedText=STORY),
                 *rows("mixed", decodedText=GOOD)[:1], *rows("mixed", decodedText="!!!!")[1:]]
        cells, summary = os.path.join(self.tmp.name, "x.cells"), os.path.join(self.tmp.name, "device-runs.csv")
        with open(cells, "w", encoding="utf-8") as fh:
            fh.writelines(f"mac onnxruntime-genai-cpu org/{name} long-context-1024-gen256\n" for name in ("short", "stuck", "lost", "mixed"))
        with open(summary, "w", encoding="utf-8", newline="") as fh:
            table = csv.DictWriter(fh, build_summary.DEVICE_FIELDS)
            table.writeheader()
            table.writerows(every)
        today = datetime.date(2026, 12, 24)
        out, _ = render_dashboard.build(cells, os.path.join(render_dashboard.ROOT, render_dashboard.DEFAULT_SCHEDULE), 10, today,
                                        summary_csv=summary, raw_dirs=[self.tmp.name])
        by = {c["model_id"]: c for c in out if c["status"] != "missing"}
        text = {name: render_dashboard.grid_text(c) for name, c in by.items()}
        self.assertIn("20.0 (the reply ended after 58 tokens (limit 256))", text["org/short"])
        self.assertIn("20.0 (the reply repeats itself)", text["org/stuck"])
        self.assertIn("— (not counted: the prompt did not reach the model (2 of 2 runs))", text["org/lost"])
        self.assertIn("20.0 ✕ left out: the reply was empty or only broken characters, so the model did not run correctly here (1 of 2 runs)", text["org/mixed"])
        self.assertEqual([by[f"org/{name}"]["decode_tps"] for name in ("stuck", "lost")], [20.0, None])
        self.assertEqual([by[f"org/{name}"]["reply_note"] for name in ("stuck", "lost")], ["the reply repeats itself", ""])
        page = {name: render_dashboard_html.grid_entry(c, 100.0)[1] for name, c in by.items()}
        self.assertIn("the reply ended after 58 tokens (limit 256)", page["org/short"])
        self.assertIn("the reply repeats itself", page["org/stuck"])
        self.assertIn("the prompt did not reach the model (2 of 2 runs)", page["org/lost"])
        md = render_dashboard.render_md(out, cells, 10, today)
        self.assertEqual(md.count("20.0 (the reply ended after 58 tokens (limit 256))"), 2)      # the grid and the detail table
        json.dumps(out)

    def test_the_reply_screen_reads_the_whole_reply(self):
        rec = record(outputSample=STUCK_LIST[:200], provenance={
            "decodedText": "results/raw/2026-12-23-x-mac/app-path-mac/a.decoded.txt"})
        self.write("app-path-mac/a.decoded.txt", STUCK_LIST)
        _, reply, whole = session_check.reply_text(self.path, rec, {})
        self.assertEqual((reply, whole, session_check.reply_rules(reply, whole)), (STUCK_LIST, True, ["reply-loop"]))
        for text, kept, want in ((STORY, True, ["reply-off-task"]), (STORY[:200], False, []), (REFUSAL, False, ["reply-off-task"]),
                                 ("!!!!", True, ["reply-empty"]), ("", True, ["reply-empty"]), (GOOD, True, [])):
            with self.subTest(text[:20], kept=kept):
                self.assertEqual(session_check.reply_rules(text, kept), want)
        self.assertNotIn("reply-loop", session_check.reply_rules(HEALTHY["25 items with one beginning and one end"]))


class MadeUpTables(unittest.TestCase):
    """What stands in a cell, on made-up records of made-up models."""
    CELLS = [  # reply, prompt tokens, does the record keep the beginning alone, what the screen said, what stands beside the number or in its place
        (GOOD, 1355, False, None, "", ""), (STUCK_LIST, 1355, False, None, "the reply repeats itself", ""),
        (EXPLAIN, 19, False, None, "the reply never mentions what was asked", ""), (REFUSAL, 1355, False, None, "the reply never mentions what was asked", ""),
        (REFUSAL, 1355, True, None, "", "only the first 200 characters of each reply were saved, and they say nothing about the topic of the prompt"),
        (REFUSAL, 1355, True, ["reply-off-task"], "", "only the first 200 characters of each reply were saved, and they say nothing about the topic of the prompt"),
        (STORY, 9, False, None, "", "the prompt did not reach the model"),
        ("handling" * 60, 1355, False, None, "", "the reply was empty or only broken characters, so the model did not run correctly here"),
        (LIST * 3, 1355, True, ["reply-off-task"], "", "only the first 200 characters of each reply were saved, and they say nothing about the topic of the prompt"),
        (LIST * 3, 1355, True, [], "", ""),
        ("\n".join(f"{i}. 手机可以实时查看视频通话，无需等待。" for i in range(1, 19)), 1355, False, ["reply-empty", "reply-loop", "reply-off-task"],
         "the reply is in Chinese and repeats itself; the question was in English", ""),
    ]

    def cell(self, reply, tokens, cut, screened, day="21", decode=40.0, model="example/model-a"):
        rows, folder = [], os.path.join(build_summary.ROOT, "results", "raw", f"2026-12-{day}-x-mac")
        for i in range(3):
            rec = record(i, decode=decode + i / 10, model={"id": model, "quantization": "int4"}, timestamp=f"2026-12-{day}T06:0{i}:00Z",
                         **{"outputSample": reply[:200]} if cut else {"decodedText": reply})
            rec["metrics"].update(promptTokenCount=tokens, generatedTokenCount=256)
            if tokens < 100:
                rec["task"] = "short-chat"
                rec["metrics"]["generatedTokenCount"] = 128
            del rec["conditions"]["textCheck"]
            screen = None if screened is None else {"cells": {build_summary.cell_key_of(rec): {"run_rules": {rec["id"]: screened}}}}
            with unittest.mock.patch.object(build_summary, "text_screen_of", return_value=screen):
                rows.append(build_summary.as_csv_row(build_summary.device_row(os.path.join(folder, f"{i}.json"), rec, {})))
        return rows

    def test_what_stands_in_each_cell(self):
        for reply, tokens, cut, screened, beside, instead in self.CELLS:
            with self.subTest(reply[:20], cut=cut, screened=screened):
                a = arm_row(self.cell(reply, tokens, cut, screened))
                if instead:
                    self.assertEqual((a["warm"], a["n"], a["prefill"], a["text_fail_flags"]), (None, 0, None, instead))
                    self.assertEqual(board.left_out_note(a), f" ✕ left out: {instead} (3 of 3 runs)")
                else:
                    self.assertEqual((round(a["warm"], 2), a["warm_n"], a["text_fail_n"], a["warm_told"]), (40.1, 3, 0, beside))

    def test_the_newest_sitting_stays_the_newest(self):
        """A model that never mentions the question in any sitting: the cell shows the newest one's number with the words beside it, and
        never falls back to an older sitting; a newest sitting without a number shows none."""
        off = [r for day, speed in (("06", 90.0), ("12", 91.0), ("19", 92.0)) for r in self.cell(REFUSAL, 1355, False, None, day, speed)]
        a = arm_row(off)
        self.assertEqual((a["campaign"], round(a["warm"], 2), a["warm_told"]), ("results/raw/2026-12-19-x-mac", 92.1, "the reply never mentions what was asked"))
        broken = [dict(r, text_check="FAIL:reply-broken", run_flags="reply-broken") if "12-19" in r["campaign"] else r for r in off]
        none = arm_row(broken)
        self.assertEqual((none["campaign"], none["warm"], none["text_fail_flags"]), (a["campaign"], None, "the reply was empty or only broken characters, so the model did not run correctly here"))

    def test_the_language_stands_beside_the_number(self):
        rows = self.cell(PORTUGUESE, 1355, False, None)
        a = arm_row(rows)
        self.assertEqual((a["warm_told"], a["warm_noted"], a["text_fail_n"]), ("", "the reply is in Portuguese, to an English question", 0))
        self.assertEqual(arm_row(rows[:2] + self.cell(GOOD, 1355, False, None)[2:])["warm_noted"], "2 of 3 replies are in Portuguese, to an English question")

    def test_a_greeting_a_person_read(self):
        a = arm_row(self.cell("I'm an AI language model, and I'm here to help you. How can I assist you today?", 1355, False, None))
        self.assertEqual((round(a["warm"], 2), a["warm_told"]), (40.1, "the reply does not answer the question"))


class FoundByReading(unittest.TestCase):
    """results/failures-found-by-reading.tsv: the failed runs that no check here marks."""

    def setUp(self):
        with open(stored_reply.READ_RUNS, encoding="utf-8") as fh:
            self.lines = [line.rstrip("\n").split("\t") for line in fh if not line.startswith("#")]

    def test_every_line_takes_one_run_out_of_every_number(self):
        self.assertEqual({len(line) for line in self.lines}, {5})
        self.assertEqual(stored_reply.found_by_reading(), {line[0]: line[2] for line in self.lines})
        self.assertEqual(len({line[0] for line in self.lines}), len(self.lines))
        for flag in {line[2] for line in self.lines}:
            self.assertEqual((run_flags.lookup(flag), flag in run_flags.SAID), ((run_flags.ENDS, run_flags.TEXT), True), flag)

    def test_what_the_summary_says_of_a_run_on_the_list(self):
        name, flag = self.lines[0][0], self.lines[0][2]
        listed = record(id=name, task="asr-rtf-librispeech-82s", outputSample="has grieved dose with her Sir Frederick Clayton.")
        for rec, want in ((listed, (f"FAIL:{flag}", flag)), ({**listed, "id": "another-run"}, ("PASS", "")),
                          ({**listed, "task": "short-chat", "decodedText": GOOD}, (f"FAIL:{flag}", flag))):
            row = build_summary.device_row("/none/r.json", rec, {}, campaign="c")
            self.assertEqual((row["text_check"], row["run_flags"]), want)

    @unittest.skipIf(left_out_records(build_summary.ROOT), "this clone has no stored records")
    def test_the_records_and_the_notes_are_there(self):
        for name, source, _, _, shown in self.lines:
            with self.subTest(name):
                path = os.path.join(build_summary.ROOT, source)
                rec = build_summary.keyed_jsonl(path)[name]
                self.assertTrue(os.path.isfile(os.path.join(build_summary.ROOT, shown.partition(", ")[0])), shown)
                # a run that a check marks needs no line here
                with unittest.mock.patch.object(stored_reply, "found_by_reading", dict):
                    self.assertEqual(stored_reply.run_flags_of(path, rec), [])


@unittest.skipUnless(os.path.isdir(os.path.join(build_summary.ROOT, "results", "raw")), "this checkout has no stored records")
class StoredRecords(unittest.TestCase):
    """How many of a sixth of the stored text runs up to 2026-12-15 get which flag. A rule that drifts moves a count; a new sitting does not."""
    COUNTS = {"reply-broken": 2,
              "reply-in-portuguese": 5,
              "reply-not-an-answer": 1,
              "reply-not-checked": 8,
              "reply-not-kept-whole": 1064,
              "reply-off-task": 3,
              "reply-over": 158,
              "reply-repeats-itself": 9,
              "reply-stopped": 54,
              "reply-without-its-prompt": 4}

    def test_two_launches_with_only_the_beginning_of_their_reply_keep_their_number(self):
        """One of a Mac and one of an iPhone, 19 December 2026: 200 characters are kept, and they restate the request. The number stands with
        these words beside it, and no check calls the reply cut, going in circles or off the question."""
        for name in ("2026-12-19-dashboard-v1-m4max-t-mac/litert-lm_litert-community_LFM3-1_7B-LiteRT_mixed_int4_gpu_ekv2048_long-context-1024-gen256_ctx2048.jsonl",
                     "2026-12-19-dashboard-v1-iphone18pro-updates-ios/device-jsonl/"
                     "litert-lm_litert-community_LFM3-1.7B-LiteRT_mixed_int4_gpu_ekv2048_long-context-1024-gen256_2026-12-19T08-31-15.714Z.json"):
            path = os.path.join(build_summary.ROOT, "results", "raw", name)
            with self.subTest(name), open(path, encoding="utf-8") as fh:
                record = json.loads(fh.read() if name.endswith(".json") else fh.readlines()[-1])
                row = build_summary.as_csv_row(build_summary.device_row(path, record, {}))
                self.assertEqual((len(record["outputSample"]), row["text_check"]), (200, "MARKED:reply-read-by-its-beginning"))
                self.assertGreater(float(row["decode_tps"]), 0)
                self.assertEqual((run_flags.noted_words([row]), run_flags.told_words([row])), (run_flags.BEGINNING_WORDS, ""))
                self.assertIn(record_truth.reply_whole(record_truth.Run(path, record, reply=record["outputSample"])), ("", None))

    def test_a_launch_whose_kept_beginning_declines_the_task_has_no_number(self):
        """A Mac, 6 October 2026: "As a Large Language Model, I must inform you that the provided text is a block of repetitive ..." """
        path = os.path.join(build_summary.ROOT, "results", "raw", "2026-10-06-dashboard-v1-m4max-longctx1024-mac",
                            "mlx-swift_mlx-community_gemma-4-e4b-it-qat-OptiQ-4bit_long-context-1024-gen256.jsonl")
        with open(path, encoding="utf-8") as fh:
            records = [json.loads(line) for line in fh if line.strip()]
        self.assertEqual([len(r["outputSample"]) for r in records], [200] * 4)
        self.assertEqual({build_summary.device_row(path, r, {})["text_check"] for r in records}, {"FAIL:reply-not-checked"})

    def test_how_many_runs_get_which_flag(self):
        with open(os.path.join(build_summary.ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
            sources = {r["source"] for r in csv.DictReader(fh)
                       if r["task"].startswith(stored_reply.TASKS) and r["campaign"].split("/")[-1][:10] <= "2026-12-15"
                       and zlib.crc32(r["source"].encode()) % 6 == 0}
        found, replies = collections.Counter(), set()
        for source in sources:
            path = os.path.join(build_summary.ROOT, source)
            if path.endswith((".jsonl", build_summary.SET_ASIDE_MAC)):
                records = build_summary.keyed_jsonl(path).values()
            else:
                with open(path, encoding="utf-8") as fh:
                    records = [json.load(fh)]
            for rec in records:
                found.update(re.sub(r"-\d+-of-\d+$", "", flag) for flag in stored_reply.flags(path, rec))
                replies.add(stored_reply.stored(path, rec)[1] or "")
        self.maxDiff = None
        self.assertEqual(dict(found), self.COUNTS)
        for reply in replies:       # letter by letter, as the two rules say it
            letters = [ch for ch in reply if ch.isalpha()]
            self.assertEqual(stored_reply.latin(reply), 2 * sum(ch.isascii() for ch in letters) > len(letters), reply)
            self.assertEqual("reply-in-chinese" in stored_reply.language(reply), 2 * sum("\u4e00" <= ch <= "\u9fff" for ch in letters) > len(letters), reply)


class NoJob(unittest.TestCase):
    def test_a_cut_reply_is_read_without_the_weekly_job(self):
        """The tables have to come out on a day on which the job itself cannot start."""
        said = """import json, os, sys, tempfile
sys.path.insert(0, sys.argv[1])
import render_leaderboard as r
with tempfile.TemporaryDirectory() as r.ROOT:
    open(os.path.join(r.ROOT, "run.log"), "w").close()
    json.dump({"runtime": "llama.cpp", "outputSample": "x" * r.SAMPLE_CUT, "provenance": {"rawLog": "run.log"}}, open(os.path.join(r.ROOT, "a.json"), "w"))
    r._whole_reply("a.json", "")
print(sorted({"session_check", "dashboard_job"} & set(sys.modules)))
"""
        here = os.path.dirname(os.path.abspath(__file__))
        self.assertEqual(subprocess.run([sys.executable, "-c", said, here], capture_output=True, text=True, check=True).stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
