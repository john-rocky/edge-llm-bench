#!/usr/bin/env python3
"""side_by_side: which rows of a cells file are compared with each other, so that a row that is measured again takes the others along.

  python3 scripts/side_by_side.py matrices/<list>.cells [--device KEY]      the sets of a list, one line each

The numbers of two engines can be put in order only when one run took both, launch by launch in turn. A row that is measured again
later runs in a generated list: the rows a week's runs left open (dashboard_job.week_reruns), the second run for a drop in speed
(regression_watch.retake_cells_text). Alone there, it would get a number of another night, and the row it is compared with would
keep its old one. So such a list takes the whole set along, in the order of the home list: its rows of the same platform, model, task
and processor, when two engines or more are among them. Where the list has the model at several bits or contexts, each is a set of its
own; a row that has no other engine at its own goes with the others. A row with no other engine beside it in its home list is
measured again alone, and so is one whose home list is gone.

A number without its partner is better than none. When what is compared with a due row cannot run (its model file, its engine or its
copy is not there), the due row runs alone the same night. When it could run and the night only has no room for all, they wait
together, for one night at most. That goes for a partner that is due itself as well: it stays due then. What the tables make of two numbers of two runs is theirs (render_leaderboard.order): no order on a
phone's CPU, and on its GPU one only where the lead is larger than two runs of one row were ever apart there. The generated list
says it in comment lines, and the job reads them there: ALONG names a row that only came along, PATIENT a due row whose set has not
waited yet.

An anchor row is in no set (it runs first, as a block), nor is a row that does not run on the phone. A newer release beside the
pinned one (beside=) comes along only where the list has no pinned row of that engine in turn: then it is the other engine's row. It
takes nobody along itself, since it is compared with its own pinned one, and nobody waits for it.

`in_turns` says whether a list compares anything at all, two builds of one engine included: such a list runs no row again after its
last round (dashboard_job.turns_env).
"""
import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GENERATED = ("rerun-", "retake-")       # the lists the job writes for rows that are measured again
ALONG = "# only to stand beside a row that is due: "
PATIENT = "# may wait one night for room for all of its set: "


def plain(row):
    """A row as it is compared: without its comment, one space between two words."""
    return " ".join(row.split("#", 1)[0].split())


def is_generated(path):
    return bool(path) and os.path.basename(path).startswith(GENERATED)


def _names():
    """The page's names of models, runtimes and bits (scripts/history_page/names.py)."""
    before = list(sys.path)
    sys.path[:0] = [os.path.join(HERE, "history_page"), HERE]       # its modules have common names: only while this one is read
    try:
        import names
    finally:
        sys.path[:] = before
    return names


class Line:
    """One row of a list that runs: `text` as written, `number` its line, `beside` the newer release it is of, and what it is
    compared by."""

    def __init__(self, text, c, names):
        file = c["opts"].get("file", "")
        self.text, self.number, self.beside = text, c["line"], c["opts"].get("beside", "")
        self.engine, self.processor, _ = names.runtime_of(c["platform"], c.get("base_arm") or c["arm"])
        self.model, self.task = names.model_name(c["model_id"], file), c["task"]
        self.bits, self.context = names.listed_file(c["model_id"], file)[1], c["opts"].get("context-tokens")
        self.place = c["platform"], self.model, self.task, self.processor      # a list may hold the rows of several platforms

    def alike(self, other):
        """Whether the two are the same row but for the engine and the file. What one of them does not say is no difference."""
        return self.place == other.place and all(
            a is None or b is None or a == b for a, b in ((self.bits, other.bits), (self.context, other.context)))


def rows_of(path, key=None):
    """[Line] of the rows of a list that run in its rounds. `key`: the device (schedule.json); a row that is excluded there does not."""
    from render_dashboard import load_cells
    names = _names()
    with open(path, encoding="utf-8") as fh:
        texts = [ln.split("#", 1)[0].strip() for ln in fh]
    return [Line(texts[c["line"] - 1], c, names) for c in load_cells(path)
             if not c["anchor"] and not c["exclude"] and (key is None or key not in c["exclude_on"])]


def sets(path, key=None):
    """[[Line]] of a list's rows that two engines or more are compared by, each set and the sets in the order of the
    list (`key`: rows_of)."""
    lines = rows_of(path, key)
    pinned = [x for x in lines if not x.beside]
    lines = pinned + [x for x in lines if x.beside and not any(x.engine == p.engine and x.alike(p) for p in pinned)]
    out = []
    for x in lines:
        found = next((s for s in out if all(x.alike(y) for y in s)), None)
        if found is None:
            out.append([x])
        else:
            found.append(x)
    for s in [s for s in out if len({x.engine for x in s}) == 1]:       # no other engine at its bits: with the others of its place
        near = [o for o in out if o is not s and s and o and o[0].place == s[0].place]
        other = next((o for o in near if len({x.engine for x in o}) == 1 and o[0].engine != s[0].engine), None) or next(
            (o for o in near if len({x.engine for x in o}) > 1), None)
        if other:
            other += s
            s.clear()
    out = [sorted(s, key=lambda x: x.number) for s in out if len({x.engine for x in s}) > 1]
    return sorted(out, key=lambda s: s[0].number)


def home_set(row, homes, key=None):
    """[Line] of the set of `row` in the first of these files that holds the row, [] when it is in none there."""
    for path in homes:
        try:
            with open(path, encoding="utf-8") as fh:
                if plain(row) not in {plain(ln) for ln in fh}:
                    continue
        except OSError:
            continue
        return next((s for s in sets(path, key) if plain(row) in {plain(x.text) for x in s}), [])
    return []


def whole_sets(rows, homes, key=None, say=None):
    """[([a row as written], [those of `rows` among them], words)]: `rows`, which are due, each with the set it stands in, in the
    order of the first due row of each. `homes`: row -> the files its set may be read from, the best first. `words` name the set
    (words_of), "" for a row that stays alone. Whatever goes wrong here costs the others their place, never the row its run
    (`say` gets the reason)."""
    out, placed, wanted = [], set(), {plain(r) for r in rows}
    for row in rows:
        if plain(row) in placed:
            continue
        try:
            found = home_set(row, homes(row), key)
        except Exception as e:      # noqa: BLE001 (the names of the page are no reason to lose a run)
            found = []
            if say:
                say(f"WARN measured again alone, what it is compared with is not known ({type(e).__name__}: {e}): {row}")
        if all(x.beside for x in found if plain(x.text) in wanted):
            found = []
        texts = [x.text for x in found] or [row]
        mine = {plain(t) for t in texts}
        placed |= mine
        out.append((texts, [r for r in rows if plain(r) in mine], words_of(found)))
    return out


def words_of(lines):
    """A set in words: "Qwen 3 0.6B short-chat on the CPU (LiteRT-LM and llama.cpp)"; "" for none."""
    if not lines:
        return ""
    engines = list(dict.fromkeys(x.engine + (f" {x.beside}" if x.beside else "") for x in lines))
    return f"{lines[0].model} {lines[0].task} on the {lines[0].processor} ({', '.join(engines[:-1])} and {engines[-1]})"


def in_turns(path, key=None, out=()):
    """Whether a list compares something: one of its rows is there twice, by two engines (sets) or by the pinned build of one and a newer
    release (beside=). `out`: the lines of the rows that the run leaves out."""
    return any(x.beside and x.number not in out for x in rows_of(path, key)) or any(
        len({x.engine for x in s if x.number not in out}) > 1 for s in sets(path, key))


def notes(texts, due, words, patient=False):
    """The comment lines that a generated list has for one set of whole_sets; [] for a row that stays alone."""
    mine = {plain(r) for r in due}
    came = [ALONG + plain(r) for r in texts if plain(r) not in mine]
    return ([f"# measured together again: {words}"] if words else []) + came + [PATIENT + plain(r) for r in due if patient and words]


def _marked(path, mark):
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    rows = {plain(ln[len(mark):]) for ln in lines if ln.startswith(mark)}
    return {n: ln for n, ln in enumerate(lines, 1) if plain(ln) in rows}


def along(path):
    """{line number: row} of the rows of a generated list that are not due themselves; {} for any other list."""
    return _marked(path, ALONG) if is_generated(path) and os.path.exists(path) else {}


def companies(path, key=None):
    """[([Line] that only came along, [Line] that is due, whether they may wait a night)] of a generated list in its order: its sets, and
    each row that is compared with nothing in it. [] when it compares nothing."""
    together = sets(path, key) if is_generated(path) and os.path.exists(path) else []
    if not together:
        return []
    came, patient, placed = along(path), _marked(path, PATIENT), {x.number for s in together for x in s}
    parts = sorted([*together, *([x] for x in rows_of(path, key) if x.number not in placed)], key=lambda s: s[0].number)
    return [([x for x in s if x.number in came], [x for x in s if x.number not in came], any(x.number in patient for x in s)) for s in parts]


def idle(path, lacking, key=None):
    """([the rows that only came along and cannot run], [those of them for which no due row is left]) of a generated list.
    `lacking`: the line numbers of all rows that cannot run now."""
    cannot = [r for n, r in along(path).items() if n in lacking]
    alone = [x.text for c, due, _ in companies(path, key) if c and all(x.number in lacking for x in due) for x in c if x.number not in lacking]
    return cannot, alone


def take_out(path, rows, why):
    """Makes these rows comments of a generated list, with the reason."""
    gone = {plain(r) for r in rows}
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("".join(f"# {why}: {ln}\n" if plain(ln) in gone else f"{ln}\n" for ln in lines))


def left_out(path):
    """{reason: [row]} of the rows that take_out and leave_out made comments of a generated list; {} for any other list."""
    out = {}
    if is_generated(path) and os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for ln in fh:
                m = re.match(r"# (.+?): ((?:android|ios|mac) \S+ \S+/\S+ .*)", ln)
                if m and not ln.startswith((ALONG, PATIENT)):
                    out.setdefault(m[1], []).append(plain(m[2]))
    return out


def leave_out(path, text, why):
    """The generated list `text` with these of its lines as comments, `why`: {line number: the reason}; {} writes it whole."""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("".join(f"# {why[n]}: {ln}\n" if n in why else f"{ln}\n" for n, ln in enumerate(text.splitlines(), 1)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cells", nargs="+")
    ap.add_argument("--device", help="the device's key in ops/dashboard-v1/schedule.json: without the rows excluded there")
    args = ap.parse_args(argv)
    for path in args.cells:
        for s in sets(path, args.device):
            print(f"{path}: {words_of(s)} (lines {', '.join(str(x.number) for x in s)})")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    sys.exit(main())
