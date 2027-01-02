"""Explain each discrepancy in the report. Keep programmatic results uncapped."""
from collections import Counter
from contextlib import contextmanager

# Set to True to enforce the original-record and release watch checks.
STOP_ON_RECORD_CHECKS = True

RULES = {
    "began": "Local date of the first start for the machine and set",
    "bits": "Launch width from the file list or the start of its label",
    "v": "medians of counted passes, then launches",
    "low": "smallest launch or lower estimate bound",
    "high": "largest launch or upper estimate bound",
    "how": "timed and estimated passes share a clock, with external timings kept separate",
    "passes": "count contributing passes",
    "runs": "count contributing launches",
    "complete": "machine and processor minimums",
    "words": "warnings carried by every number",
    "all": "all numbers in release and set order",
    "selection": "failed files, representatives, class, picks by view",
    "why": "reason for an absent choice",
    "beside": "ordered warnings, short measures, stronger alternatives",
    "days": "day by view, first day on row",
    "answers": "text or fallback of the matching answers line",
    "uncoloured": "reasons to leave a reply speed without colour, in answers, unchecked, passes, estimate order",
    "orders": "orders is false, so pairs and widths are empty and comparison fields must be absent",
    "source": "first record path with optional source_base",
    "notes": "unusable passes and distinct launch notes",
    "coverage": "shown and available runtimes",
    "newest": "newest shared group",
    "best": "comparable shown pair, no defeat by value or mark veto",
    "today-withheld": "The legacy leaderboard gives no ranking for a pair that the table ranks",
    "today-same": "The legacy leaderboard rates the two results about the same",
    "today-reversed": "The legacy leaderboard ranks the other result first",
    "file": "File fields and the most recent available launch link",
    "refused": "Reasons a shown rival prevents a distance",
    "beside_in": "Right answers beside a mark between two runtimes",
    "gap": "Distance to the number that the mark is judged against",
    "pair": "widths and factors, pair membership and barriers, row_b",
    "strongest": "directed pair against the strongest eligible opponent",
    "history": "first compatible representative of up to six numbered releases",
    "best_in": "best among these two runtimes in this row",
    "compares": "first runtime paired with every other runtime, and any two with numbers where the table states no orders",
    "open": "reasons grouped by runtime pair and affected measures",
    "undecided": "reasons why compared pairs have no ranking, grouped by runtime pair and affected measures",
    "listed": "column membership",
    "title": "title option",
    "legend": "legend option",
    "watch": "per-launch timed values and watch fields",
    "where": "launch destination",
    "input": "all destinations for one source and record",
    "left": "grouped exclusions and known ids",
    "runtimes": "runtime coverage of every row",
    "rows": "row inventory, addresses and list order",
    "page": "publication and references",
    "number": "number identity and fields",
    "lists": "list keys and JSON lines",
}


class Findings(list):
    """Keep the CLI strings and their machine addresses separate."""
    def __init__(self):
        super().__init__()
        self.coordinates = {}
        self.current = None
        self.failed = set()

    def locate(self, **where):
        self.current = where

    @contextmanager
    def record(self, key):
        """One record can supply both a first and a later reply."""
        try:
            yield
        except (Exception, SystemExit) as exc:
            if key not in self.failed:
                self.failed.add(key)
                self.locate(record=key, error=type(exc).__name__)
                self.add("input", f"Record {key}: {type(exc).__name__}: {exc}")
        finally:
            self.locate()

    def add(self, kind, text):
        self.append(text + f" [{kind} | rule {RULES[kind]}]")

    def append(self, text):
        if " | rule " not in text:
            kind = "page"
            if text.startswith(("Record ","Input ","Launch ")):
                kind = "input"
            elif "pair" in text.lower():
                kind = "pair"
            elif "number" in text.lower():
                kind = "number"
            text += f" [{kind} | rule {RULES[kind]}]"
        if self.current:
            self.coordinates[len(self)] = self.current
        super().append(text)


def report(errors):
    errors = [e["text"] if isinstance(e,dict) else e for e in errors]
    if errors:
        counts = Counter(e.rsplit(" [",1)[-1].split(" | ",1)[0] if " | rule " in e
                         else "document" for e in errors)
        for e in errors[:199]:
            print(e)
        print(f"{len(errors)} discrepancies ({min(199,len(errors))} shown) " +
              ", ".join(f"{k}={v}" for k,v in sorted(counts.items())))
