"""Which number is the answer of a GSM8K reply? One rule, for every program here that counts right answers.

A reply that was cut at the token limit counts as wrong whatever number stands in it. Only the program that got the
reply knows that, so it is decided there and not here. Tests: scripts/test_parity_gsm8k.py.
"""
import re

NUMBER = r"-?\d[\d,]*(?:\.\d+)?"


def _trim_num(v):
    """'26.00'->'26', '10.0'->'10', '0.9'->'0.9'. Stripping with `rstrip(".0")` would remove
    characters, not a suffix, and turn '20.00' into '2', so a correct "#### 20.00" would count as wrong."""
    try:
        f = float(v)
        return str(int(f)) if f == int(f) else str(f)
    except Exception:
        return v


def _last_box(text):
    r"""What stands in the last \boxed{...}, inner braces and all; None without one that closes."""
    at = text.rfind("\\boxed{")
    if at < 0:
        return None
    depth, start = 1, at + len("\\boxed{")
    for i in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if not depth:
            return text[start:i]
    return None


def _is_sum(s):
    """Whether what stands between the first number and the last "=" is a calculation: numbers and signs, one operator at least, no words."""
    s = re.sub(r"\\times|\\cdot|\\div|(?<=[\d\s])x(?=[\s\d])", "*", s)
    return not re.search(r"[^\W\d_]", s) and bool(re.search(r"[-+*/×÷][\s$\\({]*\d", s))


def extract(text):
    r"""The number directly behind the last "####" (only spaces, $, \, * or boxed{ between), or of a calculation there
    ("#### 6,000 - 3,000 = 3,000") the number behind its last "=". A numbered heading is not an answer: a number followed
    by ".", ")" or ":" and then more words on the same line ("#### 3. Then we add ...") is skipped like "#### Step 2".
    Without such a number: the one number in the last \boxed{}, and without that the last number of the reply. A reply that
    had not ended by itself within the room both programs had counts as wrong: the caller applies that."""
    if not text:
        return None
    text = re.sub(r"(?<=\d)(?:\{,\}|\\[,!])(?=\d{3}(?!\d))", ",", text)   # LaTeX thousands separators: 70{,}000 and 70\,000 are 70000
    at = text.rfind("####")
    if at >= 0:
        rest = re.sub(r"\A(?:\s|\$|\\|\*|boxed\{)+", "", text[at + 4:])
        m = re.match(NUMBER, rest)
        if m and not re.match(r"[.):][^\n]*[^\W\d_]", rest[m.end():]):
            left, _, right = rest[m.end():].split("\n")[0].rpartition("=")
            result = re.match(r"[\s$\\*{(]*(" + NUMBER + ")", right) if _is_sum(left) else None
            return _trim_num((result[1] if result else m[0]).replace(",", ""))
    box = _last_box(text[text.rfind("</think>") + 1:])           # a box in the thinking is not the answer
    if box is not None:
        end = re.sub(r"\^\s*\{?\s*\\?circ", "", box).rpartition("=")[2]
        inside = re.findall(NUMBER, end)
        if len(inside) == 1 and "^" not in end:      # two numbers, a power or none: as if there were no box
            return _trim_num(inside[0].replace(",", ""))
    found = re.findall(NUMBER, text.replace("$", "").replace("\\", ""))
    return _trim_num(found[-1].replace(",", "")) if found else None


def norm(x):
    if x is None: return None
    x = x.replace(",", "").lstrip("$")
    try:
        f = float(x); return str(int(f)) if f == int(f) else str(f)
    except: return x
