"""Compare the table's rankings with the legacy leaderboard in scripts/render_leaderboard.py using record references and summary rows."""
import csv
import importlib
import re
import sys
from collections import Counter, defaultdict
from contextlib import contextmanager, nullcontext
from pathlib import Path

from .diagnostics import Findings
from .plain import place

SUMMARY = "results/summary/device-runs.csv"
MEASURES = {"decode_tps", "prefill_tps", "ttft_ms"}
ACCESS = {"the model file of one side is not published",
          "whether anybody can download the model file of one side is not known"}


def checkout(today, records, inputs):
    if today is False:
        return None
    if today is not None:
        return Path(today).resolve()
    if records is None:
        return None
    root = Path(__file__).resolve().parents[2]
    scripts = root / "scripts"
    if not all(p.is_file() for p in (scripts/"render_leaderboard.py", scripts/"row_colours.py", root/SUMMARY)):
        return None
    raw = (root / "results/raw").resolve()
    for item in inputs:
        source = Path(item["source"])
        if source.is_absolute() or ".." in source.parts:
            continue
        path = raw / source
        if path.is_file() and path.resolve().is_relative_to(raw):
            return root


@contextmanager
def renderer(root):
    # The two scripts import each other by name and add their own search paths.
    # A second checkout in the same process must get its own copy.
    original = sys.path[:]
    saved = {k:sys.modules.pop(k) for k in ("render_leaderboard","row_colours") if k in sys.modules}
    before = set(sys.modules)
    bytecode = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        sys.path.insert(0,str(root / "scripts"))
        yield importlib.import_module("render_leaderboard"), importlib.import_module("row_colours")
    finally:
        sys.dont_write_bytecode = bytecode
        sys.path[:] = original
        for name in set(sys.modules)-before:
            path = getattr(sys.modules[name],"__file__",None)
            if path and Path(path).is_relative_to(root):
                del sys.modules[name]
        sys.modules.update(saved)


def public_files(launches, lists):
    """Absence of a warning in the publication is not proof of access."""
    marks = set()
    for launch in launches:
        file = launch.get("file") or {}
        if file.get("public") is True and file.get("mark"):
            marks.add(file["mark"])
    lines = lists.get("files",{})
    for line in lines.values() if isinstance(lines,dict) else lines:
        source = line.get("from") or ""
        if line.get("public",source.startswith(("hf:","https://huggingface.co/"))) is True:
            marks.update(m for m in [line.get("mark"),*(line.get("also") or [])] if m)
    return marks


def grouped(rows, inputs):
    destinations = defaultdict(list)
    for entry in inputs:
        if entry["went"] == "number":
            key = entry["source"], str(entry["record"]) if entry["record"] is not None else ""
            destinations[key].extend(entry["to"])
    result = defaultdict(list)
    for row in rows:
        key = row["source"].removeprefix("results/raw/"), row["source_record"]
        for number in destinations.get(key,()):
            result[number].append(row)
    return result


class Numbers:
    def __init__(self,root,program,view,inputs):
        self.board,self.colours = program
        self.numbers = view["numbers"]
        with (root/SUMMARY).open(newline="",encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.answers = self.board.long_answers(rows)
        self.groups = grouped(rows,inputs)
        self.arms = {}
        self.matches = {}

    def arm(self,i,way):
        # The same passes can supply several measures and several views.
        if (i,way) not in self.arms:
            rows = self.groups[i]
            name = self.board.plain_arm(rows[0]["runtime"])
            rows = [r for r in rows if self.board.plain_arm(r["runtime"]) == name]
            # A later-only arm would otherwise ask for the newest session of an empty list.
            if way == "later" and all(r.get("cold_run") == "True" for r in rows):
                return None
            if way == "first" and all(r.get("cold_run") == "False" for r in rows):
                return None
            options = {way:True} if way else {}
            arm = self.board.arm_row(rows,include_cpu_capped=True,**options)
            task = rows[0]["task"]
            long = re.fullmatch(r"native-benchmark-(\d+)x\d+",task)
            if long and int(long[1]) >= self.board.LONG_CONTEXT_TOKENS:
                extra = self.board.long_answer(rows,self.answers)["open"]
                arm = dict(arm,open={**(arm.get("open") or {}),**extra})
            self.arms[i,way] = rows[0]["runtime"],arm
        return self.arms[i,way]

    def first_reply(self, i):
        conditions = self.numbers.get(str(i), {}).get("conditions") or {}
        return conditions.get("reply") in ("first", "after start-up")

    def match(self,i,m,first):
        first = first or self.first_reply(i)
        key = i,m,first
        if key in self.matches:
            return self.matches[key]
        if not self.groups.get(i):
            return None
        row = self.groups[i][0]
        value = self.numbers[str(i)]["values"][m]["v"]
        for way in (("first",) if first else ("","later")):
            one = self.arm(i,way)
            if one is None:
                continue
            with reply_mode(self.board,first):
                shown = self.colours.painted(row["platform"],row["task"],one,m)
            if shown is not None and abs(shown-value) <= 0.0005*abs(value):
                self.matches[key] = one
                return one
        self.matches[key] = None

    def question(self,row,p):
        a,b,v,m = p["a"],p["b"],p["view"],p["measure"]
        first = self.first_reply(a) or "first" in row.get("condition","").split("+")
        ids = [cell.get("show",{}).get(v,{}).get(m) for cell in row["cells"].values()]
        line = {i:one for i in dict.fromkeys([*ids,a,b]) if i and (one := self.match(i,m,first))}
        if a not in line or b not in line:
            return None
        record = self.groups[a][0]
        return ask(self.board,record["platform"],record["task"],line,p,first)


@contextmanager
def reply_mode(board,first):
    """Temporarily use cold timings for first replies after pooling launches."""
    if first:
        warm = board._reads_warm
        board._reads_warm = lambda *args,**kwargs: False
    try:
        yield
    finally:
        if first:
            board._reads_warm = warm


def ask(board,platform,task,line,p,first):
    with reply_mode(board,first):
        line = board.settled(platform,task,line)
        args = platform,task,line[p["a"]],line[p["b"]],p["measure"]
        order = board.order(*args)
        if order is not None and "ab"[order[0]] == p["order"]:
            return "agree", []
        if order is not None:
            kind = "today-reversed"
        elif board.about_the_same(*args):
            kind = "today-same"
        else:
            kind = "today-withheld"
        return kind,board.not_ranked(*args)


def stated(pair):
    return (pair.get("may") is True and not pair.get("strongest") and
            pair["measure"] in MEASURES and pair.get("order") in ("a","b"))


def compare(numbers,rows,p,public,errors,count):
    count["total"] += 1
    result = numbers.question(rows[p["row"]],p)
    if result is None:
        count["unasked"] += 1
        return
    kind,reasons = result
    if kind == "agree":
        return
    a,b = p["a"],p["b"]
    left,right = (numbers.numbers[str(i)] for i in (a,b))
    if (kind == "today-withheld" and reasons and set(reasons) <= ACCESS
            and all(n["file"].get("mark") in public for n in (left,right))):
        count["public"] += 1
        return
    count[kind] += 1
    loc = place(p["row"],left["runtime"],p["view"],p["measure"],a)
    front = p[p["order"]]
    other = b if front == a else a
    answer = {"today-reversed":f"puts number {other} ahead",
              "today-same":"calls them about the same",
              "today-withheld":"states no order"}[kind]
    detail = "; ".join(reasons) if reasons else "no further reason given"
    errors.add(kind,f"{loc} paired with {right['runtime']} number {b}, the table puts number {front} ahead "
                    f"but the legacy leaderboard {answer} ({detail})")


def faults(root,view,pairs,inputs,launches=(),lists=None,*,program=None,counts=None):
    """Return diagnostic sentences. Optional counts receives one Counter per view."""
    errors = Findings()
    candidates = [p for p in pairs if stated(p)]
    if not candidates:
        return errors
    root = Path(root).resolve()
    public = public_files(launches,lists or {})
    rows = {r["id"]:r for r in view["rows"]}
    totals = {v["id"]:Counter() for v in view["views"]}
    with renderer(root) if program is None else nullcontext(program) as scripts:
        numbers = Numbers(root,scripts,view,inputs)
        for p in candidates:
            compare(numbers,rows,p,public,errors,totals[p["view"]])
    if counts is not None:
        counts.update(totals)
    parts = [f"{v} {c['unasked']} of {c['total']}" for v,c in totals.items()]
    print("Pairs that could not be checked against the legacy leaderboard by view, " + ", ".join(parts),file=sys.stderr)
    return errors
