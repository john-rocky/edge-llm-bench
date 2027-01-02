"""The clocks and qualifications of a number, in the order of the measures."""
import re


CIRCLES = "the reply went round in circles"
GARBLED = "the reply is garbled"
COUNT, AGAINST = "count", "against"
UNCOMPARED = "answers counted, not compared yet"


def uncoloured(book, n):
    """List each reason once, using only the number's own reply speed."""
    rate = n.values.get("decode_tps")
    if book.orders or not rate:
        return []
    reasons = []
    if n.ok is False or any(book.aside(w).get("spoiled") is True for w in n.asides):
        reasons.append("answers")
    if n.ok is None or n.ok and n.uncompared:
        reasons.append("unchecked")
    if "decode_tps" in n.incomplete:
        reasons.append("passes")
    if rate["how"] == "estimate":
        reasons.append("estimate")
    return reasons


def clock_word(value, high):
    if value["how"] == "outside":
        return "another clock"
    if high and value["v"] == value.get("high") and (value.get("low") or 0) <= 0:
        return "estimate, or less"
    if not high and value["v"] == value.get("low") and value.get("high") is None:
        return "estimate, or more"
    return "estimate"


def unfinished(samples):
    """What a number says where the app left the engine running: the end of the reply that was asked for is unknown, whatever the other passes tell."""
    running = {p.get("ran_on") is True for group in samples for p, _ in group}
    if True in running:
        where = " in some of the passes" if False in running else ""
        return f"the app did not stop the engine{where}, so there is no time to the end of the reply"


def another_length(count, asked):
    """What a whole time says of its reply, unless 9 to 11 tenths of the tokens that the task asks for were written."""
    if count and asked and not 9*asked <= 10*count <= 11*asked:
        return f"for a reply of {int(count + 0.5):,} tokens ({asked:,} asked)"


def clock_words(book, values, unfinished, length):
    """The clock of each value, then whether it is a sum, then the length of another reply than was asked for, then why the time of the reply is absent."""
    result = {}
    for m, line in book.measures.items():
        value = values.get(m, {})
        texts = []
        if value.get("how") in ("estimate", "outside"):
            texts.append(clock_word(value, line.get("better") == "high"))
        if value.get("made"):
            texts.append("added up from the engine's own times")
        if m == "total_ms" and value and length:
            texts.append(length)
        if m == "total_ms" and unfinished:
            texts.append(unfinished)
        if texts:
            result[m] = texts
    return result


def apart_from_numbers(book, word):
    """A word of a line with a sign, as far as it is no number. Any other word is itself."""
    line = book.aside(word).get("id", "")
    return (line, tuple(re.split(r"\d+(?:[.,]\d+)*", word))) if "*" in line else word


def head_notes(book, n, mode):
    """What a number says of itself in the head of the table next to its reply speed, without what is in Details or about another measure."""
    skipped = {book.aside_text(w) for w in n.asides
               if book.aside(w).get("machine", "*") != "*" or
               "measures" in book.aside(w) and "decode_tps" not in (*book.aside(w)["measures"], *book.aside(w).get("also_at", ()))}
    found = set()
    for word in n.words:
        owner = next((m for m,line in book.measures.items() if word.startswith(n.measure_label(line)+": ")), "decode_tps")
        if word in skipped or owner != "decode_tps":
            continue
        text = word.removeprefix(book.measures[owner]["label"]+": ")
        for line in book.lines("words").values():
            pattern = "".join(".*" if c == "*" else re.escape(c) for c in line["text"])
            if mode in line.get("views",[mode]) and re.fullmatch(pattern,text,re.DOTALL):
                break
        else:
            line = {}
        if line.get("place") != "details":
            found.add(word)
    return found


def collect(section, words, measures):
    for slot,text in enumerate(words):
        if text and (not isinstance(text,tuple) or text[1] in measures):
            section[slot,text].extend(measures)


def aside_texts(b, n, asides, ms, details):
    # A shared label takes its last place in the list. If any rule names
    # measures, show the label once for each measure covered by any of them.
    places = {b.aside_text(w):i for i,w in enumerate(asides)}
    measured = {b.aside_text(w) for w in asides if b.aside(w).get("measures")}
    words = [None] * len(asides)
    for w in n.asides:
        line = b.aside(w)
        text = b.aside_text(w)
        if text in measured:
            for m in ms:
                if m in line.get("measures", ms) or m in line.get("also_at", ()):
                    details[places[text]+1,(text,m)].append(m)
        else:
            words[places[text]] = text
    return words


def render(b, picks, section):
    # Within a single kind of warning, read across the measures in list
    # order even when the first and last belong to the same program.
    result = []
    for (slot,w),ms in section.items():
        if isinstance(w,tuple):
            result.append(((slot,b.ranks["measure"][w[1]]),dict(text=w[0],measure=w[1])))
        elif len(ms) == len(picks):
            result.append(((slot,-1),w))
        else:
            result.extend(((slot,b.ranks["measure"][m]),dict(text=w,measure=m)) for m in ms)
    return [item for _,item in sorted(result,key=lambda entry:entry[0])]
