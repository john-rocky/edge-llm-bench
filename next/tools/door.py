"""Which of the sets that have arrived wait before their numbers go on the page?

Only a set that is not on the page yet is asked about, and only where GitHub builds the page (next/tools/morning.py --hold): a page that is made on
your own computer shows every set. The records of a set that waits stay in results/raw. For one build its folder is moved out of the way, so the
page is made as if it had not arrived. Four things let a set wait:

  far      a reply speed more than 20 percent from the page's last number of the same row, program, file and release (waits.py). A second
           evening settles it: a set that agrees with the first within 10 percent goes, and then the first goes too. One that agrees with the
           page goes alone. When neither holds, a person looks.
  first    the first set of a program or of a question on a machine, only where the variable READ_FIRST of the repository is on. A person looks
  garbled  a reply with words twice in a row. A person reads the first one of a row and file, as the fault can lie in the measuring. Once the page
           shows that row and file with the word beside each of its numbers, the next ones go. One that next/replies.py has no word for always waits
  alone    only where READ_FIRST is on: a set that was planned with one program and has no number of that program and file to stand beside, or its
           speed has moved from it (waits.py --alone), until the page has one. And a set of several programs of which only one was measured. A person looks

waits.json beside the page names each set that waits: why, since when, and what it needs, "second evening", "person" or "nothing". The next build
reads it from the page that is out. A person decides with a line in next/tools/held.jsonl, and the last line of a set counts:

  {"set": "FOLDER of results/raw", "goes": true, "why": "WORDS"}      false: it stays in the list and off the page. A set that is on the page stays there
"""
from datetime import date, timedelta
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import first_of_kind
import replies
import waits

NAME = "waits.json"
LINES = Path(__file__).with_name("held.jsonl")
FILES = Path(__file__).resolve().parents[1] / "lists/files.jsonl"
GARBLED = "the reply is garbled"      # the word of a number whose reply next/replies.py calls garbled
NEW = ", garbled for the first time"
SECOND, PERSON, NOTHING = "second evening", "person", "nothing"
OFTEN, WEEK, AGAIN, MONTH, LATE = 6, 7, 3, 30, 4      # six sets of a machine in seven days, a row for the third time in thirty, a person after four days without a second evening
BESIDE = "a later set did not agree with it"
ALONE = ", and no second evening came"


def lines(text):
    """({set: its last line}, what is wrong with the others)"""
    found, wrong = {}, []
    for at, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        try:
            one = json.loads(line)
            if not isinstance(one["set"], str) or type(one["goes"]) is not bool:
                raise ValueError
            found[one["set"]] = one
        except (KeyError, TypeError, ValueError):
            wrong.append(f"{LINES.name}, line {at} is left out: it needs a set and true or false for goes")
    return found, wrong


def before(data):
    """The list of the page that is out. (None: it could not be read, and the sets are asked anew.)"""
    try:
        old = json.loads(data)
        for entry in old["waits"]:
            entry["needs"], entry["why"], entry["kind"], entry["set"] + "", date.fromisoformat(entry["since"])
        for entry in old["went"]:
            entry["set"] + "", date.fromisoformat(entry["since"])
        return old
    except (KeyError, TypeError, ValueError):
        return None


def sitting(folder):
    """The name that the machine itself gave the set"""
    try:
        name = json.loads((folder / "plan.json").read_bytes()).get("sitting")
    except (AttributeError, OSError, ValueError):
        name = None
    return name if isinstance(name, str) and re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._-]*", name) else ""


def programs(asked):
    """The most programs that one row of the page gets from these"""
    rows = {}
    for a in asked:
        rows.setdefault((a["model"], a["processor"], a["task"], str((a.get("conditions") or {}).get("bits"))), set()).add(a["runtime"])
    return max(map(len, rows.values()), default=0)


def alone(folder):
    """Did this set measure one program only? "planned" = as it was asked to, "left" = nothing came of the others. None: no, or it compares two releases of it."""
    plan, _, ended = waits.read(folder)
    asked = [row["asked"] for row in plan["rows"]]
    measured = [row["asked"] for row in plan["rows"] if any(ended.get(launch["id"]) for launch in row.get("launches", []))]
    if programs(measured) > 1 or len({a["runtime"] for a in measured}) == 1 and len({a.get("release") for a in measured}) > 1:
        return None
    return "planned" if measured and programs(asked) == 1 else "left"


class Set:
    """A set with its reply speeds, {(row, kind of reply, pause): (speed, evening)}"""
    def __init__(self, folder):
        self.folder, self.name, self.speeds, self.machine, self.far = folder, folder.name, {}, None, set()
        try:
            for (row, role), (speed, evening, (self.machine, pause)) in waits.speeds(folder).items():
                self.speeds[row, role, pause] = speed, evening
        except (ArithmeticError, AttributeError, KeyError, OSError, TypeError, ValueError):
            pass        # the question to waits.py says it
        self.evening = max((evening for _, evening in self.speeds.values()), default="")

    def beside(self, other):
        return self.speeds.keys() & other.speeds.keys() if self.machine == other.machine else set()

    def as_earlier(self, other):
        return {key[:2]: self.speeds[key] for key in self.beside(other)}


class Door:
    def __init__(self, records, page, was, held, today, first=False):
        """page = (view, inputs) of the page that is out, or None when it cannot be read. was = its list, held = the persons' lines"""
        self.records, self.held, self.today, self.first, self.said = records, held, today, first, []
        self.was = {entry["set"]: entry for entry in was["waits"]}
        self.went = {entry["set"]: entry["since"] for entry in was["went"]}
        self.list, self.sets, self.beaten, self.fault, self.page = {}, {}, set(), None, None
        self.out = {row["source"].split("/")[0] for row in page[1]} if page else set()
        self.blind = page is None
        try:
            self.page = None if self.blind else waits.Page(page[0])
        except Exception as error:      # whatever the page's new form is
            self.fault = type(error).__name__

    def days(self, since):
        return (self.today - date.fromisoformat(since)).days

    def run(self):
        there = {path.parent.name for path in self.records.glob("*/plan.json")}
        self.sets = {name: Set(self.records / name) for name in there - self.out}
        for name, line in self.held.items():
            if name not in there:
                self.said.append(f"{name} has a line in {LINES.name} and is not there")
            elif name in self.out and not line["goes"]:
                self.said.append(f"{name} is on the page already, so its line in {LINES.name} changes nothing")
        for one in sorted(self.sets.values(), key=lambda s: (s.evening, s.name)):
            line = self.held.get(one.name)
            if line and line["goes"]:
                self.goes(one)
            elif line:
                self.wait(one, "line", NOTHING, str(line.get("why") or "a person's line"))
            else:
                self.decide(one)
        for name, entry in self.was.items():
            if entry["kind"] == "far" and name in there and name not in self.list:
                self.went.setdefault(name, entry["since"])
        went = [dict(set=name, since=since) for name, since in sorted(self.went.items()) if self.days(since) < WEEK]
        return dict(waits=[self.list[name] for name in sorted(self.list)], went=went)

    def wait(self, one, kind, needs, why):
        old = self.was.get(one.name)
        since = old["since"] if old and old["kind"] == kind else self.today.isoformat()     # for another reason it begins to wait today
        self.list[one.name] = dict(set=one.name, sitting=sitting(one.folder), kind=kind, why=why, since=since, needs=needs)

    def goes(self, one):
        """Its numbers come after those of the sets that wait for a second evening: one that it does not agree with has lost."""
        for other in self.far_ones(one):
            for key in one.beside(other):
                if key[:2] in other.far and one.speeds[key][1] > other.speeds[key][1] and abs(one.speeds[key][0] / other.speeds[key][0] - 1) > waits.TWICE:
                    self.beaten.add(other.name)
                    entry = self.list[other.name]
                    if entry["needs"] == SECOND or entry["why"].endswith(ALONE):
                        entry.update(needs=NOTHING, why=f"{entry['why'].removesuffix(ALONE)}, {BESIDE}")

    def far_ones(self, one):
        """The sets that wait for their speed and have a row of this one, the latest first"""
        return [self.sets[name] for name, entry in reversed(self.list.items()) if entry["kind"] == "far" and one.beside(self.sets[name])]

    def decide(self, one):
        old = self.was.get(one.name)
        if self.blind:
            if old:
                self.list[one.name] = old
            return
        if self.fault:
            if old:
                self.list[one.name] = old
            else:
                self.wait(one, "page", NOTHING, f"the page has another form ({self.fault}), the next build asks again")
            return
        try:
            single = alone(one.folder) if self.first else None
            answer = waits.ask(self.page, one.folder, alone=single == "planned")
            stops = {row: self.stops(found) for row, found in answer.garbled.items()}
            garbled = {row: answer.garbled[row] for row, why in stops.items() if why is not None}
            one.far = answer.far
            answer.garbled = garbled
            why = answer.text() + (NEW if NEW in stops.values() else "")
            if answer.first and self.first:
                why += f", {self.look(one)}"
        except Exception as error:      # a set that nobody can read holds up no page
            self.wait(one, "unread", PERSON, f"it could not be laid beside the page ({type(error).__name__})")
            return
        if answer.nothing or garbled:
            self.wait(one, "garbled" if garbled else "unread", PERSON, why)
        elif answer.first and self.first:
            self.wait(one, "first", PERSON, why)
        elif single == "left":
            self.wait(one, "alone", PERSON, "; ".join(filter(None, [why, "of the programs that were planned together at most one was measured"])))
        elif answer.alone:
            self.wait(one, "alone", PERSON, why)
        elif answer.far:
            self.speed(one, old, answer, why)
        else:
            self.goes(one)

    def stops(self, found):
        """None: each number of this row, program, file and kind of reply on the page has the word beside it, and this set goes with the word too.
        Otherwise a person looks, and this is what to add to the reason."""
        new = None
        for record, _, text, _ in found:
            if record.get("broken"):      # it gives no number, now and later, and the page names the reason
                continue
            if not replies.garbled(text):
                return ""
            # Passes without their texts: next/read/told.py puts what the record alone holds down to the reply after the start.
            kinds = {p.get("role", "later") for p in record.get("passes") or [] if replies.garbled(p.get("reply") or "")} or {"first", "after start-up"}
            there = [n for n in self.page.of(record["machine"], record["model"], record["task"], record["processor"])
                     if waits.who(n) == waits.who(record) and n["file"].get("mark") == (record.get("file") or {}).get("mark")
                     and n["conditions"]["reply"] in kinds]
            if any(GARBLED not in (n.get("words") or []) for n in there):
                return ""
            if not there:
                new = NEW
        return new

    def look(self, one):
        try:
            files = [json.loads(line) for line in FILES.read_text(encoding="utf-8").splitlines() if line.strip()]
            found = first_of_kind.look(dict(rows=[row for rows in self.page.rows.values() for row in rows], numbers=self.page.numbers), one.folder,
                                       {f["mark"]: f["bytes"] for f in files if f.get("mark") and f.get("bytes")},
                                       {f["mark"]: f["made_for"] for f in files if f.get("mark") and f.get("made_for")})
            return "; ".join(dict.fromkeys(found)).replace("\n", " ") or "nothing else is wrong with it"
        except Exception as error:
            return f"first_of_kind.py could not tell ({type(error).__name__})"

    def speed(self, one, old, answer, why):
        old = old if old and old["kind"] == "far" else None
        if old and old["needs"] == NOTHING:
            self.list[one.name] = old
            return
        unlike = []
        for other in self.far_ones(one):
            entry = self.list[other.name]
            if entry["needs"] == NOTHING or other.name in self.beaten or self.days(entry["since"]) > MONTH:      # a machine that measures once a week has its second evening after seven days
                continue
            second = waits.ask(self.page, one.folder, other.as_earlier(one))
            if not second.far:
                self.goes(one)
                return
            if second.differ & other.far:      # where the earlier one was as the page, it waits for another row
                unlike.append(entry)
        lost = [name for name, entry in self.list.items() if entry["kind"] == "far" and entry["needs"] == NOTHING and self.days(entry["since"]) < MONTH
                and {key[:2] for key in one.beside(self.sets[name])} & one.far]
        since = old["since"] if old else self.today.isoformat()
        if unlike:
            for entry in unlike:
                if entry["needs"] != PERSON:
                    entry.update(needs=PERSON, why=f"{entry['why']}, and a later set agrees neither with it nor with the page")
            needs, why = PERSON, f"{why}, and an earlier set that waits has another speed too"
        elif old and old["needs"] == PERSON:
            needs, why = PERSON, old["why"]
        elif answer.passed:
            needs, why = NOTHING, f"{why}, {BESIDE}"
        elif len(lost) >= AGAIN - 1:
            needs, why = PERSON, f"{why}, for the third time in {MONTH} days, and no later set agreed"
        elif not old and self.often(one) >= OFTEN:      # those that waited before it still wait for their second evening
            needs, why = PERSON, f"{why}, after {OFTEN} sets of this machine in {WEEK} days"
        elif self.days(since) > LATE:
            needs, why = PERSON, why + ALONE
        else:
            needs = SECOND
        self.wait(one, "far", needs, why)

    def often(self, one):
        """How many other sets of its machine began to wait for their speed in the last days"""
        since = {name: entry["since"] for name, entry in {**self.was, **self.list}.items() if entry["kind"] == "far"} | self.went
        return sum(self.days(day) < WEEK and self.of_machine(name) == one.machine for name, day in since.items())

    def of_machine(self, name):
        if name not in self.sets and (self.records / name / "plan.json").is_file():
            self.sets[name] = Set(self.records / name)
        return self.sets[name].machine if name in self.sets else None
