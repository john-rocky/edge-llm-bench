"""Read the evidence for faster runs and for other public files of a runtime."""
import re
from collections import defaultdict
from datetime import date
from urllib.parse import unquote, urlsplit

from .readings import pause_differs
from .limits import exact, label, multiplier, value_text
from .placement import label_releases
from .rank import REPLY
from .words import COUNT, UNCOMPARED

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def named(book, mark):
    """Include the names of the same content with and without a companion."""
    primary = (book.files.lookup(mark) or {}).get("mark", mark)
    names = {primary, mark}
    for line in book.lines("files").values():
        if line.get("mark") == primary:
            names.update(line.get("also", ()))
    return names


def eligible(marks, answers):
    lines = [answers[k] for k in marks if k in answers]
    latest = max((row.get(COUNT, "") for row in lines), default="")
    return all(row.get("ok") is not False for row in lines if row.get(COUNT, "") == latest)


def file_name(n):
    file = n.data["file"]
    link = urlsplit(file.get("link", ""))
    if link.scheme == "https" and link.netloc == "huggingface.co":
        parts = link.path.removeprefix("/").split("/")
        if not all(parts):
            return file.get("name")
        if len(parts) >= 5 and parts[2] == "blob":
            return unquote(parts[-1])
        if len(parts) == 4 and parts[2] == "tree":
            return unquote("/".join(parts[:2]))
    return file.get("name")


def other_file(book, n, z):
    if z.variant[2] == n.variant[2] or z.mark in named(book, n.mark):
        return
    name = file_name(z)
    if name and name == file_name(n):
        if any(mark and mark.startswith(("name:", "rev:")) for mark in (n.mark, z.mark)):
            return
        return f"another file named {name}"
    return name or "another file"


def release_names(b):
    """Place labels on copies so the numbers keep their original labels."""
    numbers = {n: n.data.copy() for n in b.numbers}
    groups = defaultdict(list)
    for n, data in numbers.items():
        groups[n.row[0], n.rt].append(data)
    label_releases(numbers.values(), b.lines("short_names").values(), groups.values())
    return {n: data.get("label") or re.sub(r"[0-9a-fA-F]{20,}", lambda m: m[0][:9], data["release"])
            for n, data in numbers.items()}


def burden(z, m, *, measure_only=False):
    """What goes against a number named beside another one."""
    short = z.incomplete.get(m)
    if not measure_only:
        short = z.short or short
    return [text for text in (not z.tier[0] and "not a release", short, z.ok is None and "answers not checked") if text]


def faster_set(replay, key, n, names):
    """Compare the two reply picks of this cell before rounding either speed."""
    b = replay.book
    row, mode, rt = key
    if mode == "fastest" or "fastest" not in b.views:
        return
    z = replay.places[row, "fastest", rt].picks.get(REPLY)
    if not z or z is n or pause_differs(n.data, z.data) or z.values[REPLY]["how"] != "timed" or "answers" in z.data.get("uncoloured", ()):
        return
    if exact(z.values[REPLY]["v"]) <= multiplier(5) * exact(n.values[REPLY]["v"]):
        return
    file = other_file(b, n, z)
    if not file and z.series == n.series:
        return
    version = names[z]
    parts = []
    if z.series != n.series or version != names[n]:
        parts.append(f"{label(b, z)} {version}")
    if file:
        parts.append(file)
    speed = value_text(b, z, REPLY, z.data["values"][REPLY]["v"])
    text = f"decoded faster in another set of runs: {speed} {b.measures[REPLY]['unit']} with {' and '.join(parts)}"
    day = date.fromisoformat(z.display_date)
    ground = [f"{version} on {MONTHS[day.month-1]} {day.day}, {day.year}", *burden(z, REPLY, measure_only=True)]
    if z.uncompared:
        ground.append(UNCOMPARED)
    return dict(text=text, measure=REPLY, ground="; ".join(ground), number=z.id)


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
        marks = [other] if isinstance(other, str) else other
        kinds = {(b.files.lookup(k) or {}).get("kind") for k in marks} - {None}
        files = [named(b, k) for k in marks]
        if not any(eligible(marks, answers) for marks in files):
            continue
        tried = {place for marks in files for k in marks for place in places.get(k, ())}
        file = b.files.group(dict(mark=line.get("file", "*")))
        required = {k: line[k] for k in ("runtime", "processor", "model", "task") if line.get(k, "*") != "*"}
        for n in shown:
            if not kinds.issubset(b.lines("runtimes").get(n.rt, {}).get("kinds", ())):
                continue
            if (n.row[:4], n.rt) in tried or file not in ("*", n.mark):
                continue
            if line.get("machine", "*") not in ("*", n.row[0], "kind:" + str(b.kinds.get(n.row[0]))):
                continue
            if all(n.x.get(k) == v for k, v in required.items()):
                text = f"another public file may decode faster and was not timed in this task: {line['name']}"
                notes[n, REPLY].setdefault(text, dict(measure=REPLY, text=text, ground=line["says"]))
    return {key: list(entries.values()) for key, entries in notes.items()}
