"""Read the evidence for other public files of a runtime."""
from collections import defaultdict

from .rank import REPLY


def named(files, mark):
    """A file by every mark of its line. A name alone may be the same file, and then it was timed."""
    line = files.lookup(mark) or {}
    return {k for k in (mark, line.get("mark"), *(line.get("also") or ())) if k}


def untimed(replay):
    """Look up each file in all the numbers, then apply its line to the replay's choices."""
    b = replay.book
    if b.orders or not b.lines("forms"):
        return {}
    places, notes, answers = defaultdict(set), defaultdict(dict), b.lines("answers")
    for n in b.numbers:
        places[n.mark].add((n.row[:4], n.rt))
    shown = {place.picks[REPLY] for place in replay.places.values() if place.picks.get(REPLY)}
    for line in b.lines("forms").values():
        if "other" not in line or line.get("measure", "*") not in ("*", REPLY):
            continue
        other = line["other"]
        files = [named(b.files, k) for k in ([other] if isinstance(other, str) else other)]
        if not [marks for marks in files if all(answers.get(k, {}).get("ok") is not False for k in marks)]:
            continue
        tried = {place for marks in files for k in marks for place in places.get(k, ())}
        file = b.files.group(dict(mark=line.get("file", "*")))
        required = {k: line[k] for k in ("runtime", "processor", "model", "task") if line.get(k, "*") != "*"}
        for n in shown:
            if (n.row[:4], n.rt) in tried or file not in ("*", n.mark):
                continue
            if line.get("machine", "*") not in ("*", n.row[0], "kind:" + str(b.kinds.get(n.row[0]))):
                continue
            if all(n.x.get(k) == v for k, v in required.items()):
                text = f"another public file may decode faster and was not timed in this task: {line['name']}"
                notes[n, REPLY].setdefault(text, dict(measure=REPLY, text=text, ground=line["says"]))
    return {key: list(entries.values()) for key, entries in notes.items()}
