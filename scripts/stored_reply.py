"""The reply a run printed, as its record keeps it, and what that reply says of the run's speed: the one rule for every
table (the summary writes it into run_flags and text_check, and scripts/run_flags.py says what each flag does).

A run gives no number, only the reason, when its reply

  NO_PROMPT   answers an empty message, because the prompt never reached the model (no_prompt);
  BROKEN      is empty, or broken characters only (broken, fragment);
  ONE_WORD    is the same word over and over (one_word): the engine did not answer. Where every engine that ran the model says it,
              the model does, and the number stands with that word beside it (build_summary.mark_the_models_word);
  UNCHECKED   failed a check by its beginning alone, and the record keeps no more: nobody can say whether it is any good
              (verdict);
  UNFIT       is whole words that do not fit the recording or the image. No line of code here can tell: such runs stand in a
              list (found_by_reading).

Its number stands with the reason beside it, and no order is read from it, when its reply

  REPEATS     goes round in circles (repeats);
  OFF_TASK    never mentions what was asked (off_task);
  NO_ANSWER   does not answer, as a person read it (READ_BY_HAND): no line of code here can tell.

A coherent reply in another language than the question (language) is a word beside the number, which keeps its order.

Where several engines ran the model and every one has the same reason, the model does it, and their order stands
(render_leaderboard.settled). A run whose reply ended before its token budget keeps its speed with "the reply
ended after 58 tokens (limit 256)" beside it, and no order is read from that speed (STOPPED, render_leaderboard.unlike). A record that keeps only the
beginning of the reply is one nobody checked, never one that passed (NOT_WHOLE).

repeats() reads the whole reply, thinking included:

  1. fewer than half of its pieces of six characters are different (alike), and
  2. fewer than NEW_AT_THE_END of the words in the last third of its characters are new to it, numbers aside;

or it ends in a passage of a quarter of its words (SAID_AGAIN) that stands in it before, word for word: a long round of which
the token budget cut the second turn, so that lines 1 and 2 see a reply that is still half new.

The second line narrows the first: it lets a repetitive healthy reply through, such as a list whose items share their
beginning and their end, code, or a poem with a refrain, as long as each part says something new. It does not separate
every loop from every list. A JSON array of like objects, a list of HTML links, a rhyme that grows by a line a verse and
an answer that says its own plan again word for word still read as stuck (test_stored_reply.py); on the stored replies of
2026-12-23 it takes no healthy one.
"""
import functools
import os
import re
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "android", "bench"))
from parsers import (RE_CHINESE, RE_LLAMA_BRACKET, RE_LLAMA_LOG, RE_ORTGENAI_OUTPUT, litert_replies, litert_reply,  # noqa: E402
                     llama_cli_reply, parse_llama_two_pass, text_integrity, WRONG_LANGUAGE)
from bench_common import JAPANESE_TASK, TEXT_KINDS
import run_flags  # noqa: E402
from run_flags import BROKEN, LANGUAGE, NO_ANSWER, NO_PROMPT, OFF_TASK, ONE_WORD, REPEATS, UNCHECKED  # noqa: E402

# The runs of one row print one reply as a rule, and each question to a reply reads all of it: the answers are kept.
once_a_reply = functools.lru_cache(maxsize=4096)
SCAN_MAX_BYTES = 20_000_000     # content scans skip larger files
SAMPLE, KEPT = 200, 4000        # the characters outputSample keeps: most runners' cut, and the app's longest reply
TASKS = ("short-chat", "long-context-")     # the tasks whose reply is one text to one question
OTHER_TASKS = ("vl-", "asr-rtf-")       # an answer about an image, a transcript of speech: only an empty or broken one is looked for
PROMPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompts", "text")
READ_RUNS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "results", "failures-found-by-reading.tsv")
STOPPED, OVER, NOT_WHOLE = "reply-stopped-{}-of-{}", "reply-over-{}-of-{}", "reply-not-kept-whole"   # the run counts
DIFFERENT, FEWEST = 0.5, 60     # the share of a reply's pieces that is not a loop's, and the characters it takes to say so
NEW_AT_THE_END = 0.12
SAID_AGAIN, PASSAGE = 0.25, 20      # the share of a reply's words, and the fewest words. On the stored replies of 2026-12-23: 0.39 in the one it is for, 0.13 in the next
RE_LONGER, QUOTED = re.compile(r"[^\W\d_]{5,}"), 5       # restates_the_request: the prompt's longer words, and how many of them quote it
RE_REQUEST = re.compile(r"(?i)\brequests?\b")       # "user" and "prompt" also stand before an echo, as the name of the one who speaks
# words that decline the task, wherever they stand in such a beginning. The prompt's own words decline nothing: what "a cloud model cannot" do, blocks that
# are not to be summarized and hold no information
RE_DECLINES = re.compile(r"(?i)\b(?:(?<!cloud model )can(?:not| not|['\u2019]t)|(?:won['\u2019]t|will not)(?! (?:summari[sz]e|evaluate))|unable|not (?:able|possible)|"
                         r"declin\w+|refus\w+|apolog\w+|sorry|unfortunately|unclear|no question|"
                         r"do(?:es)?(?: not|n['\u2019]t) (?:have|contain) (?:an?|any) (?:\w+ )?(?:question|task|request|instruction)s?)\b")
RE_WORD = re.compile(r"[^\W\d_]+")
A_REPLY = 32        # tokens: a shorter reply of one word can be a right answer ("Yes.")
# a word or a number; in a script without spaces (Thai to Khmer, Chinese, Japanese) one character
RE_PIECE = re.compile(r"[\u0e00-\u0eff\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff]|[^\W\u0e00-\u0eff\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff]+")
RE_TAG = re.compile(r"<[^<>\s]*>")      # </think>, <pad>, <|im_end|>
RE_PORTUGUESE = re.compile(r"\b(?:não|você|uma|em|são|é|inteligência)\b", re.I)      # no Spanish word among them
RE_GLUED = re.compile(r"([A-Za-z]{2,40}?)\1{7,}")
# a reply that starts by saying that the model cannot do what was asked
RE_REFUSES = re.compile(r"\W*(?:I(?:'m|\u2019m| am) (?:sorry|unable)|I (?:cannot|can't|can\u2019t|can not)|as an? (?:\w+ )?language model)\b", re.I)
RE_LITERT_LOG = re.compile(r"^└ .*\n?", re.M)     # the second line of a LiteRT log entry, on the console with the reply
NUMBERS = frozenset(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen "
    "nineteen twenty first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth "
    "fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth".split())


def read_text(path, limit=SCAN_MAX_BYTES):
    """A text file's content, or None when it is binary (NUL in the first 8 KB), too big or
    unreadable."""
    try:
        if os.path.getsize(path) > limit:
            return None
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", "replace")


def alike(reply):
    """Whether fewer than half of a reply's pieces of six characters are different. Coherent prose of 200 characters sits near
    0.95, "handlinghandling" near 0.05."""
    reply = reply.strip()
    pieces = [reply[at:at + 6] for at in range(len(reply) - 5)]
    return len(reply) >= FEWEST and len(set(pieces)) < DIFFERENT * len(pieces)


def new_at_the_end(reply):
    """The share of the words in the last third of a reply's characters that it did not use before; 0 where no word is
    left there, only signs or numbers. Its very last word may be cut by the token budget and is left out, and so are
    numbers: an item's number is new in a stuck list too."""
    reply = reply.strip()
    words = [(m.start(), m.group().lower()) for m in RE_WORD.finditer(reply)][:-1]
    third = len(reply) * 2 // 3
    before = {word for at, word in words if at < third}
    end = [word for at, word in words if at >= third and word not in NUMBERS]
    return len(set(end) - before) / len(end) if end else 0.0


def said_again(words):
    """How many words at the end of a reply stand earlier in it in the same order, one after the other; numbers are no words."""
    text, low, high = f" {' '.join(words)} ", 0, len(words)
    while low < high:       # what holds for a passage holds for its end
        n = (low + high + 1) // 2
        passage = f" {' '.join(words[-n:])} "
        low, high = (n, high) if text.find(passage) < len(text) - len(passage) else (low, n - 1)
    return low


@once_a_reply
def repeats(reply):
    """Whether a reply goes round in circles: the module's lines, or one word again and again ("1. [Item 1] 2. [Item 2]"). The
    one rule: the runners' gate (cell_gate.py) and the short questions (answer_check.py) ask it too."""
    words = [word.lower() for word in RE_WORD.findall(reply)][:-1]       # the last one may be cut
    return ((len(words) > 9 and len(set(words)) == 1) or (alike(reply) and new_at_the_end(reply) < NEW_AT_THE_END)
            or said_again(words) >= max(PASSAGE, SAID_AGAIN * len(words)))


def one_word(reply, tokens=None):
    """Whether a reply of A_REPLY tokens or more says at most two different words, more than four of them: "the the the", "yes no yes no".
    Its last word may be cut by the token budget. Where the record has no token count (llama-cli prints none), a word is one token at least."""
    words = [word.lower() for word in RE_PIECE.findall(RE_TAG.sub(" ", reply))]
    return (tokens or len(words)) >= A_REPLY and len(words) > 5 and len(set(words[:-1])) <= 2


@once_a_reply
def latin(reply):
    """Whether a reply is written in the prompt's letters, most of it."""
    letters = "".join(filter(str.isalpha, reply))
    return 2 * len(letters.encode("ascii", "ignore")) > len(letters)


READ_BY_HAND = {"I'm an AI language model, and I'm here to help you. How can I assist you today?": NO_ANSWER}


@functools.lru_cache(maxsize=None)
def found_by_reading():
    """{record id: flag} of the failed runs in results/failures-found-by-reading.tsv, which also says what is wrong with each and where
    results/raw/ shows it."""
    lines = (read_text(READ_RUNS) or "").splitlines()
    return {record: flag for record, _, flag, _, _ in (line.split("\t") for line in lines if line.strip() and not line.startswith("#"))}


def language(reply):
    """The flag of a reply in one of the two other languages in which models have answered the English prompts, as a list ([] = none)."""
    return [flag for flag, name in LANGUAGE.items() if name in _languages(reply)]


@once_a_reply
def _languages(reply):
    letters = "".join(filter(str.isalpha, reply))
    return (*["Chinese"] * (2 * len(RE_CHINESE.findall(letters)) > len(letters)), *["Portuguese"] * (len(RE_PORTUGUESE.findall(reply)) > 3))


# A reply of up to 199 words fails with two different slips, one of up to 299 words with three. Of 1,946 pieces of plain English
# with 190 words each, one had two.
WORDS_PER_SLIP = 100
NEVER_AFTER_AN_ARTICLE = set("the a an of is was are were be been with from as that this these those it they we you he she than but".split())
RARELY_AFTER_AN_ARTICLE = set("on in at by to for not then if and or".split())  # "an on device model", "a to do list", "a and b"
NEVER_TWICE = set("of and or with from as at if but not than then they we this these those are were been".split())


def word_slips(text):
    """The different slips in the order of the words: an article right before a word that cannot follow it ("the of", "a the"),
    and a small word twice in a row ("of of"). A text of words in random order has many. What one writer always does counts
    once: the words of RARELY_AFTER_AN_ARTICLE are one slip together. "Model A and model B" and "the IT team" are none."""
    words = re.findall(r"[A-Za-z]+(?:[-'\u2019\u2010\u2011][A-Za-z]+)*|[^\sA-Za-z]", text)
    slips = set()
    for word, after in zip(words, words[1:]):
        if word in ("the", "The", "a", "an", "An"):
            if after in NEVER_AFTER_AN_ARTICLE:
                slips.add(f"the {after}")
            elif after in RARELY_AFTER_AN_ARTICLE:
                slips.add("the on")
        elif after in NEVER_TWICE and word.lower() == after:
            slips.add(f"{after} {after}")
    return slips


def garbled(text, slips=None):
    """Does the reply have more slips in word order than ordinary English?"""
    if slips is None:
        slips = len(word_slips(text))
    return slips >= 2 and slips * WORDS_PER_SLIP > len(text.split())


@once_a_reply
def broken(reply):
    """Whether a reply is empty or broken characters only: no word beside its tags, one sign again and again, or most of it one
    piece of a word again and again with nothing between ("[nodeelehandlinghandlinghandling")."""
    reply = RE_TAG.sub(" ", reply)
    glued = max(map(len, (m[0] for m in RE_GLUED.finditer(reply))), default=0)
    return not RE_WORD.search(reply) or len(set("".join(reply.split()))) == 1 or 2 * glued > len(reply)


@once_a_reply
def fragment(reply):
    """Whether a whole reply is one string without a space, as ".setVertical-align-center": no sentence, so no answer. Asked of
    the prompt's letters only, since Chinese and Japanese have no spaces."""
    return latin(reply) and len(RE_TAG.sub(" ", reply).split()) == 1


@functools.lru_cache(maxsize=None)
def prompt_words(task):
    """How many words the prompt of a text task has (prompts/text/<task>.txt). For a long context without a file, half the tokens
    its name says: a word of these prompts is 1.5 tokens and more. None for any other task."""
    text, size = read_text(os.path.join(PROMPTS, f"{task}.txt")), re.match(r"long-context-(\d+)", task or "")
    return len(re.findall(r"\w+", text)) if text is not None else int(size.group(1)) // 2 if size else None


@functools.lru_cache(maxsize=None)
def task_budgets():
    """{text task: its token budget} (prompts/text/budgets.tsv)."""
    lines = (read_text(os.path.join(PROMPTS, "budgets.tsv")) or "").splitlines()
    return {task: int(tokens) for task, tokens in (line.split("\t") for line in lines if line.strip())}


def no_prompt(rec):
    """Whether the prompt did not reach the model: the engine counted no more prompt tokens than the prompt has words. A word
    is a token at least and a full stop is one more, so the text cannot have been in there. What is counted is the chat
    markup around an empty message."""
    tokens, words = (rec.get("metrics") or {}).get("promptTokenCount"), prompt_words(rec.get("task"))
    return tokens is not None and words is not None and tokens <= words


@once_a_reply
def off_task(reply, whole=True):
    """Whether a reply names nothing of what was asked (parsers.text_integrity's subject). Asked only of a reply in the prompt's
    letters, since the subject is looked for in English, and of a beginning only where the model refuses: any other model can
    name the subject later."""
    return latin(reply) and not text_integrity(reply)["taskTerms"] and bool(whole or RE_REFUSES.match(RE_TAG.sub(" ", reply)))


@functools.lru_cache(maxsize=None)
def longer_words(task):
    """The different words of more than four letters in the prompt of a text task."""
    return {word.lower() for word in RE_LONGER.findall(read_text(os.path.join(PROMPTS, f"{task}.txt")) or "")}


def restates_the_request(reply, task):
    """Whether the beginning of a reply restates the request, as a model does that thinks first: it speaks of the request, and at least
    QUOTED different longer words in it are the prompt's. That says nothing of the answer. A greeting has no words of the prompt, and
    a bare echo of the prompt does not speak of it. One that declines the task (RE_DECLINES) is no such beginning."""
    return bool(RE_REQUEST.search(reply)) and not RE_DECLINES.search(reply) and len({word.lower() for word in RE_LONGER.findall(reply)} & longer_words(task)) >= QUOTED


def counted(rec):
    """(generated tokens, token budget) of a run. The budget is the record's own, else the task's; a record without a token
    count (llama-cli prints none) says nothing: None."""
    made = (rec.get("metrics") or {}).get("generatedTokenCount")
    budget = ((rec.get("parameters") or {}).get("maxTokens") or (rec.get("conditions") or {}).get("outputTokenBudget")
              or task_budgets().get(rec.get("task")))
    return (made, budget) if made and budget else None


def stopped(rec):
    """counted() of a run whose reply ended before its budget, else None. One token less is the whole budget: ExecuTorch and
    ONNX Runtime do not count the token the prompt gives."""
    found = counted(rec)
    return found if found and found[0] < found[1] - 1 else None


def over(rec):
    """counted() of a run whose reply went past its budget, else None. LiteRT-LM could write on past it: in the Mac and iPhone app
    until the engine itself got the budget (2026-11-09), in its Android program up to v0.19.0. Its counters then describe the
    longer reply. One token more is the whole budget, as one less is (stopped)."""
    found = counted(rec)
    return found if found and found[0] > found[1] + 1 else None


def cut_sample(sample):
    """Whether an outputSample may be only the beginning of the reply: it is as long as a runner cuts it, in code points
    (the Python runners) or in the characters a reader sees (the app: a combining mark, a joiner and what it joins, a
    skin tone or the line feed of a CR LF adds none)."""
    if isinstance(sample, str):     # the count of characters below is never more than the length, and of ASCII only a CR LF makes it less
        if len(sample) <= SAMPLE or len(sample) >= KEPT:
            return len(sample) == SAMPLE or len(sample) >= KEPT
        if sample.isascii():
            return len(sample) - sample.count("\r\n") == SAMPLE
    seen = sum(not (unicodedata.category(ch) in ("Mn", "Me", "Mc") or ch in "\u200c\u200d" or "\U0001f3fb" <= ch <= "\U0001f3ff"
                    or before == "\u200d" or before + ch == "\r\n")
               for before, ch in zip(" " + sample, sample))
    return SAMPLE in (len(sample), seen) or len(sample) >= KEPT


def files_of(path, name):
    """Where a file that the record at `path` names may lie: beside the record (its own path there, or its name alone),
    or at the results/raw/ path the Mac runners write, in the tree the record lies in."""
    base = os.path.dirname(os.path.abspath(path))
    yield os.path.join(base, name)
    yield os.path.join(base, os.path.basename(name))
    mark = os.path.join("results", "raw") + os.sep
    if mark in name and mark in base + os.sep:
        yield os.path.join((base + os.sep).partition(mark)[0], mark, name.partition(mark)[2])


def stored(path, rec, read=read_text):
    """(where, reply, whole) of the reply a record's run printed; (None, None, False) when nothing keeps it. whole: up
    to the reply's end. Read from the record's own whole copy, the text file it names, its outputSample, which most
    runners cut, or its engine log, by the runner's own parsers."""
    for key in ("decodedText", "response"):
        if isinstance(rec.get(key), str):
            return key, rec[key], True
    prov = rec.get("provenance") or {}
    for p in files_of(path, prov["decodedText"]) if prov.get("decodedText") else ():
        text = read(p)
        if text is not None:
            return os.path.basename(p), text, True
    sample = rec.get("outputSample")
    if sample is not None:
        return "outputSample", sample, not cut_sample(sample)
    where, reply = from_log(path, rec, read) if prov.get("rawLog") else (None, None)
    return where, reply, reply is not None


def whole_reply(path, rec, read=read_text):
    """The full reply, if kept in the record or a file it names."""
    where, reply, whole = stored(path, rec, read)
    if not whole and where == "outputSample":
        _, reply, whole = stored(path, {**rec, "outputSample": None}, read)
    return reply if whole else None


def same_text(without, with_helper):
    """Whether every counted pass of both halves wrote exactly the same text."""
    if not without or not with_helper or None in without or None in with_helper:
        return "—"
    return "yes" if len(set(without + with_helper)) == 1 else "no"


def from_log(path, rec, read):
    """(the engine log's name, the reply read out of it); (None, None) without a log this knows how to read."""
    p = os.path.join(os.path.dirname(path), os.path.basename(rec["provenance"]["rawLog"]))
    text = read(p)
    if text is None:
        return None, None
    rt, said = rec.get("runtime") or "", rec.get("conditions") or {}
    if said.get("countedPass") and said.get("iterationIndex"):      # a phone's launch of two passes: this record's own reply
        replies = ([one["reply"] for one in parse_llama_two_pass(text)[0]] if rt.startswith("llama.cpp") else
                   litert_replies(text) if rt.startswith("litert-lm") else [])
        if replies:
            at = said["iterationIndex"] - 1
            return (os.path.basename(p), RE_LITERT_LOG.sub("", replies[at])) if at < len(replies) else (None, None)
    if rt.startswith("llama.cpp"):
        reply = llama_reply(text)
        return (None, None) if reply is None else (os.path.basename(p), reply)
    if rt.startswith("onnxruntime-genai"):
        m = RE_ORTGENAI_OUTPUT.findall(text)
        return (os.path.basename(p), m[-1].strip()) if m else (None, None)
    if rt.startswith("litert-lm"):
        out = text.split("===ENGINE_OUTPUT===", 1)[-1]
        if re.search(r"^.* Running single-turn conversation\s*$", out, re.M):
            return os.path.basename(p), RE_LITERT_LOG.sub("", litert_reply(text))
        return os.path.basename(p), litert_main_reply(out)
    return None, None


def flags(path, rec, read=read_text):
    """The run flags a text task's record gets from its reply (the module's list), one reason at most, and its
    language. What is left of a cut reply can still show that it repeats itself, is broken or refuses, never that it does not.
    One that refuses and went on to its token budget may have answered after that: whole replies of that kind do (2026-12-23).
    A record of OTHER_TASKS gets BROKEN or nothing. A run of any task that stands in the list of found_by_reading() gets its flag from
    there and no other."""
    if rec.get("id") in found_by_reading():
        return [found_by_reading()[rec["id"]]]
    task = str(rec.get("task") or "")
    if not task.startswith(TASKS + OTHER_TASKS):
        return []
    _, reply, whole = stored(path, rec, read)
    known = reply is not None
    if task.startswith(OTHER_TASKS):
        # One letter, a single character in another script or a number can be a whole answer.
        if known and whole and re.fullmatch(r"\s*(?:[^\W_]|[0-9]+)\s*", reply):
            return []
        return [BROKEN] if known and broken(reply) else []
    legacy_topic = task not in TEXT_KINDS
    japanese = task == JAPANESE_TASK
    screen = text_integrity(reply, japanese=True)["flags"] if japanese and known else ()
    # the first one is the cause: a model that got no prompt answers anything
    reason = [flag for flag, hit in ((NO_PROMPT, lambda: no_prompt(rec)), (BROKEN, lambda: known and broken(reply)),
                                     (ONE_WORD, lambda: known and one_word(reply, (rec.get("metrics") or {}).get("generatedTokenCount"))),
                                     (REPEATS, lambda: known and (repeats(reply) or "text-repetition-loop" in screen)),
                                     (BROKEN, lambda: whole and (fragment(reply) or "text-empty-or-degenerate" in screen)),
                                     (WRONG_LANGUAGE, lambda: whole and WRONG_LANGUAGE in screen),
                                     (UNCHECKED, lambda: legacy_topic and known and not whole and not stopped(rec) and off_task(reply, whole)),
                                     (OFF_TASK, lambda: legacy_topic and known and not language(reply) and off_task(reply, whole)),
                                     (NO_ANSWER, lambda: whole and READ_BY_HAND.get(reply.strip()) == NO_ANSWER)) if hit()][:1]
    spoken = language(reply) if known and not japanese and reason not in ([NO_PROMPT], [BROKEN], [ONE_WORD]) else []
    length = [name.format(*found) for name, found in ((STOPPED, stopped(rec)), (OVER, over(rec))) if found]
    return reason + spoken + length + ([] if whole or reason else [NOT_WHOLE])


def run_flags_of(path, rec, read=read_text):
    """Every flag of a run: those of its record (run_flags.flags_of) and those of its reply."""
    found = flags(path, rec, read)
    return list(dict.fromkeys([f for f in run_flags.flags_of(rec) if not _outdone(f, found)] + found))


def _outdone(flag, found):
    """Whether what the reply shows (`found`) overrules a flag of the runner's check or the session check's screen. Both count
    words and look for the subject in English only, so a reply with words in it that repeats itself is not empty, and one
    read here is off the question only when off_task says so. The screen, which gives reply-off-task, read no more of a reply
    than the record keeps; the runner's check read all of it."""
    same = run_flags.SAME.get(flag, flag)
    return (same == BROKEN and (REPEATS in found or ONE_WORD in found)) or (same == REPEATS and ONE_WORD in found) or (same == OFF_TASK and OFF_TASK not in found
                                                     and (NOT_WHOLE not in found or flag == OFF_TASK))


def verdict(check, found, begun=lambda: False):
    """The summary's text_check of a run: `check`, the verdict of the runner or the screen, set right by the flags of its reply.
    "FAIL:<reasons>" = no number; "MARKED:<reasons>" = the number stands with them beside it, in no order; "" = not checked.
    begun: whether the beginning, where the record keeps no more, restates the request (restates_the_request). The screen missed the
    subject in there, which can come later: the number stands, its order too, and its words say that the reply cannot be judged."""
    said = check.partition(":")[2].split(",") if check.startswith("FAIL") else []
    reasons = {}        # one name for each: {what it means: the name it had first}
    for flag in [f for f in said if not _outdone(f, found)] + why(found):
        reasons.setdefault(run_flags.SAME.get(flag, flag), flag)
    ends = [flag for flag in reasons.values() if not run_flags.counts(flag)]
    told = [reason for reason, flag in reasons.items() if run_flags.counts(flag)]
    if said and not reasons and NOT_WHOLE in found:
        ends, told = ([], [run_flags.BEGINNING]) if begun() else ([UNCHECKED], [])
    return "FAIL:" + ",".join(ends) if ends else "MARKED:" + ",".join(told) if told else "" if said else check


def why(found):
    """The flags among `found` that say something against the reply: they take the number away, or every order from it."""
    return [flag for flag in found if flag in run_flags.SAID]


# llama-cli b8999 between its prompt echo and the reply: a spinner drawn with backspaces
RE_SPINNER = re.compile(r"(?:[|/\\ -]\x08)+")
RE_LLAMA_PRINT = re.compile(r"^\w+_print: ")


def llama_reply(text):
    """The reply llama-cli printed: after its prompt echo ("> …", the first 500 bytes and
    " ... (truncated)" for a long prompt) and the backspace spinner that follows it, up to the
    "[ Prompt: … ]" line, its *_print: lines (common_memory_breakdown_print) and -lv 4 log lines
    taken out. Without the spinner, android/bench/parsers.llama_cli_reply; None without an echo (a
    launch that never got so far)."""
    out = text.split("===ENGINE_OUTPUT===", 1)[-1]
    stop = RE_LLAMA_BRACKET.search(out)
    out = out[:stop.start()] if stop else out
    echo = re.search(r"(?m)^> ", out)
    if not echo:
        return None
    spin = RE_SPINNER.search(out, echo.start())
    if not spin:
        # the echo of a long prompt has several lines and ends with these words; the parser cuts its first line only
        return llama_cli_reply(text).rpartition(" ... (truncated)")[2].strip()
    kept = [RE_LLAMA_LOG.sub("", ln) for ln in out[spin.end():].splitlines()
            if not RE_LLAMA_PRINT.match(ln)]
    return "\n".join(kept).strip()


# the on-device sampler's lines run_cell.py interleaves with the engine's console
RE_SAMPLER_LINE = re.compile(r"^(?:[A-Za-z_]+:\t.*|CPU[A-Z]+ .*|[A-Z_]+ policy\d.*)$")
RE_ENGINE_LOG_LINE = re.compile(r"^(?:INFO|WARNING|ERROR|VERBOSE|DEBUG): .*$|^[IWEF]\d{4} \d\d:\d\d:")


def litert_main_reply(out):
    """The reply litert_lm_main's short-chat launch streamed: between its input_prompt line and
    the column-zero BenchmarkInfo marker (android/bench/parsers.py module doc), the engine's and
    the sampler's log lines taken out."""
    start = re.search(r"^input_prompt: .*$", out, re.M)
    body = out[start.end():] if start else out
    stop = re.search(r"(?m)^BenchmarkInfo:\s*$", body)
    body = body[:stop.start()] if stop else body
    kept = [ln for ln in body.splitlines()
            if not RE_SAMPLER_LINE.match(ln) and not RE_ENGINE_LOG_LINE.match(ln)]
    return "\n".join(kept).strip()
