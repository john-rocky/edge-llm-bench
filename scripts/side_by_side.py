#!/usr/bin/env python3
"""side_by_side: which rows of a cells file are compared with each other.

  python3 scripts/side_by_side.py matrices/<list>.cells [--device KEY]      the sets of a list, one line each

The numbers of two engines can be put in order only when one run took both, launch by launch in turn. A set is the rows of one
platform, model, task and processor, when two engines or more are among them. Where the list has the model at several bits or contexts,
each is a set of its own; a row that has no other engine at its own goes with the others.

An anchor row is in no set (it runs first, as a block), nor is a row that does not run on the phone. A newer release beside the
pinned one (beside=) is in a set only where the list has no pinned row of that engine in turn: then it is the other engine's row.

`in_turns` says whether a list compares anything at all, two builds of one engine included: such a list runs no row again after its
last round (dashboard_job.turns_env).
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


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
