"""What a new reply says of its run. A problem: the program did not work, and the launch gives no number. A remark: the number counts,
and this word of the list `asides` stands beside it. An old record keeps the verdict that it has."""
import collections
import functools
import re
import unicodedata

# Letters that stand together in ordinary replies: Chinese and Japanese count as one writing, Greek and mathematical ones as formulas.
ONE = dict.fromkeys(("HIRAGANA", "KATAKANA", "KATAKANA-HIRAGANA", "FULLWIDTH", "HALFWIDTH", "IDEOGRAPHIC", "BOPOMOFO"), "CJK")
FORMULA = {"GREEK", "MATHEMATICAL", "MODIFIER", "MICRO", "FEMININE", "MASCULINE", "SUPERSCRIPT", "SUBSCRIPT",
           "DOUBLE-STRUCK", "SCRIPT", "BLACK-LETTER", "OHM", "KELVIN", "ANGSTROM"}
NO_SPACES = {"CJK", "THAI", "LAO", "KHMER", "MYANMAR"}


@functools.lru_cache(maxsize=None)
def writing(letter):
    if letter.isalpha() and (name := unicodedata.name(letter, "?").split()[0]) not in FORMULA:
        return ONE.get(name, name)


def problem(reply, tokens):
    """One sentence, or None. None of it says that an answer is right."""
    if not reply.strip():
        return "The reply is empty."
    letters = [c for c in reply if writing(c)]
    writings = {writing(c) for c in letters}
    if len(writings) > 2:
        return f"The reply mixes the letters of {len(writings)} languages."
    different = set(re.findall(r"[^\W\d_]{2,}", reply.casefold()))
    if writings & NO_SPACES:        # no space between two words: pairs of letters stand for them
        different.update(map("".join, zip(letters, letters[1:])))
    if tokens is not None and tokens >= 64 and len(different) < 10:
        return f"The reply has {tokens} tokens and only {len(different)} different words."


# A small English word that is said twice in a row, as in "on on the box in in room 9". Other words may well be: "that that", "very very", "long long" in C,
# and "xa xa" in the languages that double a word to change its sense. "They rely on on-device models" and "AND and OR" have none.
# No text of a reply under results/raw holds more than one, so three mean that the reply is garbled.
TWICE = re.compile(r"(?<![^\W_])((?i:a|an|and|are|as|at|by|for|from|in|is|it|of|on|or|the|to|was|with))(?=[ \t]+\1(?!\w|[-\u2010\u2011]))")


def garbled(reply):
    """Whether a reply says small words twice in a row, again and again. The page asks this of every record when it is made, so the rule can change."""
    return len(TWICE.findall(reply)) > 2


AGAIN, OTHER = "the reply repeats itself", "the reply never mentions what was asked"
WORD = re.compile(r"[^\W\d_]+")
NUMBERS = frozenset("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty "
                    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth "
                    "seventeenth eighteenth nineteenth twentieth".split())


def repeats(reply):
    """Whether a reply goes round in circles. Its last word may be cut, and the number of an item is new in a stuck list too."""
    reply = reply.strip()
    found = [(m.start(), m[0].lower()) for m in WORD.finditer(reply)][:-1]
    words = [word for _, word in found]
    if len(words) > 9 and len(set(words)) == 1:
        return True
    # Most pieces of six letters stand in it more than once, and its last third has hardly a word that is new.
    pieces = [reply[at:at + 6] for at in range(len(reply) - 5)]
    if len(reply) >= 60 and len(set(pieces)) < len(pieces) / 2:
        third = len(reply) * 2 // 3
        before, end = {word for at, word in found if at < third}, [word for at, word in found if at >= third and word not in NUMBERS]
        if not end or len(set(end) - before) < .12 * len(end):
            return True
    # Or its last quarter stands in it before, word for word.
    n = max(20, -(-len(words) // 4))
    text, passage = f" {' '.join(words)} ", f" {' '.join(words[-n:])} "
    return len(words) > n and text.find(passage) < len(text) - len(passage)


def off_topic(reply, says):
    """Does a reply lack every word that one to its question holds? It can also repeat itself."""
    letters = collections.Counter(filter(None, map(writing, reply)))
    # Of a reply in other letters than these words they say nothing. The b of a \b is no letter of theirs.
    return bool(says and letters and not re.search(says, reply, re.IGNORECASE)
                and letters.most_common(1)[0][0] in set(map(writing, re.sub(r"\\.", "", says))))


def remark(reply, says=None):
    """A word of the list `asides`, or None.
    says = the "says" of a task: an expression that a reply to its question holds somewhere, in capitals or not."""
    if repeats(reply):
        return AGAIN
    if off_topic(reply, says):
        return OTHER
