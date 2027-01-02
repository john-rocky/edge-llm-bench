"""Check a contract 1, 2 or 3 view without selecting or ranking measurements."""

import json
import math
import re
import sys
from datetime import date, datetime
from itertools import zip_longest
from urllib.parse import urlsplit


DIMENSIONS = ("machine", "processor", "task", "model", "condition")
CATALOGS = ("measures", "views", *(key + "s" for key in DIMENSIONS), "runtimes")


LABELLED = "bits as labelled, not read from the file"
ROUNDED = 1e-6          # the numbers of the table keep seven digits: two values nearer than this are the same one


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _name(value):
    """Keep even a malformed key or a multiline id on one diagnostic line."""
    if not _text(value):
        return "<missing or invalid>"
    return value if value.isprintable() else json.dumps(value)[1:-1]


def calendar_day(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def _timestamp(value):
    if not _text(value) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
        value, re.ASCII
    ):
        return False
    try:
        # Older Python versions allow only three or six fractional digits.
        datetime.fromisoformat(value[:19])
    except ValueError:
        return False
    return True


def _winner(cell):
    """Whether any view of a cell marks a number as the best."""
    if not isinstance(cell, dict):
        return False
    pairs = cell.get("best_in")
    views = [cell.get("best"), *(pairs.values() if isinstance(pairs, dict) else ())]
    return any(any(v.values()) for v in views if isinstance(v, dict))


def _at(value, *keys):
    """What stands below these keys, or None where one of them is missing."""
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _https(value):
    if not _text(value) or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return False
    try:
        url = urlsplit(value)
        # Accessing port also checks its syntax and range.
        return url.scheme == "https" and bool(url.hostname) and url.port != 0
    except ValueError:
        return False


def _number_id(ref):
    if type(ref) is int:
        try:
            return str(ref)
        except ValueError:  # Python may limit decimal conversion of huge integers.
            pass
    return None


def _finite(value):
    # bool is an int in Python. A huge JSON integer may overflow a browser number.
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def digits_error(measure):
    def count(value):
        return type(value) is int and 0 <= value <= 100

    name = _name(measure.get("id"))
    if "digits" not in measure:
        return f'missing "digits" for measure {name}'
    digits = measure["digits"]
    if count(digits):
        return None
    invalid = f"{name}: digits must be an integer from 0 to 100 or [size, count] steps decreasing to 0"
    if not isinstance(digits, list) or not digits:
        return invalid
    previous = math.inf
    for step in digits:
        if not isinstance(step, list) or len(step) != 2:
            return invalid
        size, places = step
        if not _finite(size) or size >= previous or not count(places):
            return invalid
        previous = size
    return None if previous == 0 else invalid


def _presence(rows):
    """What each table shows, and what it has a number of at all. Conditions and measures are immaterial."""
    tables, measured = {}, {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("cells"), dict):
            continue
        key = tuple(row.get(field) for field in DIMENSIONS[:3])
        if not all(map(_text, key)) or not _text(row.get("model")):
            continue
        pairs = tables.setdefault(key, set())
        for runtime, cell in row["cells"].items():
            show = _at(cell, "show")
            if isinstance(show, dict):
                pairs.update((view, row["model"], runtime) for view, numbers in show.items() if numbers)
            if _at(cell, "all") or isinstance(show, dict) and any(show.values()):
                measured.setdefault(key, set()).add((row["model"], runtime))
    return tables, measured


def _declared(entry, ids):
    """The writer sorts object keys, so restore catalog order only for those."""
    fields = ("machine", "processor", "task", "at")
    table = tuple(_at(entry, field) for field in fields)
    views = _at(entry, "views")
    if not isinstance(views, dict) or not views or set(entry) != {*fields, "views"}:
        yield table + (None, None, None)
        return
    for view in sorted(views, key=lambda key: ids["views"].get(key, ())):
        models = views[view]
        if not isinstance(models, dict) or not models:
            yield table + (view, None, None)
            continue
        for model in sorted(models, key=lambda key: ids["models"].get(key, ())):
            runtimes = models[model]
            if not isinstance(runtimes, list) or not runtimes:
                yield table + (view, model, None)
                continue
            for runtime in runtimes:
                yield table + (view, model, runtime)


def _pair_name(pair):
    if pair is None:
        return "no further entry"
    fields = ("machine", "processor", "task", "at", "view", "model", "runtime")
    return ", ".join(f"{key} {_name(value)}" for key, value in zip(fields, pair))


class _Check:
    def __init__(self, root):
        self.root = root
        self.positions = {}
        self.errors = []
        self.findings = []
        self.version = 1
        self.unlisted = set()       # conditions, and runtimes, that no list names: they are compared with nothing
        self.unlisted_runtimes = set()
        self.labels = []
        self.compare_members = {}
        self.leading = {}           # the first runtime of each comparison, and the others that it is held against
        self.row_cells = {}
        self.ids = {}
        self.one_day = set()
        self.no_order = set()       # measures by which two runtimes are not compared
        self.numbers = {}
        self.days = {}
        self.used = set()

    def position(self, path):
        # Catalogs and numbers must be indexed before checking references.
        # Recover input order only on errors, caching the key order of each
        # object. Missing fields follow the supplied fields of their object.
        item = self.root
        order = []
        for key in path:
            if isinstance(item, dict):
                if id(item) not in self.positions:
                    self.positions[id(item)] = {k: i for i, k in enumerate(item)}
                order.append(self.positions[id(item)].get(key, len(item)))
                item = item.get(key)
            elif isinstance(item, list):
                order.append(key)
                item = item[key]
            else:
                break
        return order

    def place(self, path):
        """Render a structural path with the row and cell context readers use."""
        name, *parts = path
        if parts and name == "numbers":
            name += f"[{_name(parts.pop(0))}]"
        elif parts and name == "rows":
            i = parts.pop(0)
            row = self.root["rows"][i]
            name += f"[{i}]"
            if isinstance(row, dict):
                name += f" ({_name(row.get('model'))}, {_name(row.get('condition'))})"
            if len(parts) >= 2 and parts[0] == "cells":
                name += f", runtime {_name(parts[1])}"
                parts = parts[2:]
                if len(parts) >= 2 and parts[0] in ("show", "best"):
                    name += f", view {_name(parts.pop(1))}"
                    if parts[0] == "show" and len(parts) > 1:
                        # The diagnostic itself names the selected measure.
                        parts = []
                elif len(parts) >= 3 and parts[0] == "best_in":
                    name += f", view {_name(parts.pop(2))}"
        for key in parts:
            if type(key) is int and 0 <= key <= sys.maxsize:
                name += f"[{key}]"
            else:
                name += "." + _name(key)
        return name

    def error(self, where, message, *, at=None):
        order = self.position(at if at is not None else where)
        text = f"{self.place(where)}: {message}"
        self.errors.append((order, text))
        entry = dict(text=text)
        if len(where) > 1 and where[0] == "numbers" and str(where[1]).isdigit():
            entry["number"] = int(where[1])
            number = self.numbers.get(where[1])
            if isinstance(number, dict) and number.get("runtime"):
                entry["runtimes"] = [number["runtime"]]
            rows = self.root.get("rows")
            for row in rows if isinstance(rows, list) else ():
                if not isinstance(row, dict) or not isinstance(row.get("cells"), dict):
                    continue
                for cell in row["cells"].values():
                    if (isinstance(cell, dict) and isinstance(cell.get("all"), list)
                            and entry["number"] in cell["all"]):
                        entry["row"] = row.get("id")
                        if isinstance(cell.get("show"), dict):
                            entry["views"] = [v for v,picks in cell["show"].items()
                                              if isinstance(picks,dict) and entry["number"] in picks.values()]
        elif len(where) > 1 and where[0] == "rows":
            row = self.root["rows"][where[1]]
            if isinstance(row, dict) and row.get("id"):
                entry["row"] = row["id"]
                if len(where) > 3 and where[2] == "cells":
                    entry["runtimes"] = [where[3]]
                for key in where[3:]:
                    if key in self.ids.get("views", {}):
                        entry["views"] = [key]
                        break
        self.findings.append(entry)

    def obj(self, value, where):
        if isinstance(value, dict):
            return value
        self.error(where, "expected an object")
        return {}

    def array(self, value, where):
        if isinstance(value, list):
            return value
        self.error(where, "expected a list")
        return []

    def strings(self, value, where):
        for i, item in enumerate(self.array(value, where)):
            if not _text(item):
                self.error(where + (i,), "expected nonempty text")

    def once(self, said, where):
        """Nothing stands twice in one list."""
        seen = []
        for i, item in enumerate(said):
            if item in seen:
                self.error(where + (i,), "said twice")
            seen.append(item)

    def fields(self, obj, where, required=(), optional=()):
        for key in required:
            if not _text(obj.get(key)):
                self.error(where + (key,), "expected nonempty text")
        for key in optional:
            if key in obj and not isinstance(obj[key], str):
                self.error(where + (key,), "expected text")

    def source(self, obj, where):
        if "source" in obj:
            self.fields(obj, where, ("source",))

    def link(self, obj, where):
        value = obj.get("link", "")
        if value != "" and not _https(value):
            self.error(where + ("link",), "expected an HTTPS URL or an empty string")

    def day(self, value, where):
        result = calendar_day(value)
        if result is None:
            self.error(where, "expected a real date in YYYY-MM-DD form")
        return result

    def register(self, item, where, seen):
        key = item.get("id")
        if not _text(key):
            self.error(where, "id must be a nonempty string", at=where + ("id",))
        elif key in seen:
            self.error(where, f"duplicate id {_name(key)}, first listed at {self.place(seen[key])}",
                       at=where + ("id",))
        else:
            seen[key] = where

    def reference(self, key, catalog, where):
        if isinstance(key, str) and key in self.ids[catalog]:
            return True
        if not _text(key):
            self.error(where, f"expected a nonempty string id from {catalog}")
        else:
            self.error(where, f"{_name(key)} is not listed in {catalog}")
        return False

    def catalog(self, root, name):
        seen = self.ids[name] = {}
        entries = self.array(root.get(name), (name,))
        if isinstance(root.get(name), list) and not entries:
            self.error((name,), "expected at least one entry")
        for i, item in enumerate(entries):
            where = (name, i)
            if not isinstance(item, dict):
                self.error(where, "expected an object")
                continue
            self.register(item, where, seen)
            self.fields(item, where, ("label",), ("about",))
            if name in ("runtimes", "models"):
                self.link(item, where)
            if name == "runtimes" and "counted_apart" in item:
                path = where + ("counted_apart",)
                self.strings(item["counted_apart"], path)
                if isinstance(item["counted_apart"], list):
                    self.once(item["counted_apart"], path)
            if name == "runtimes" and _text(item.get("label")):
                self.labels.append(item["label"])
            if name in ("machines", "processors", "tasks") and item.get("id") == "*":
                self.error(where, "id * is reserved for All", at=where + ("id",))
            if name == "processors" and _text(item.get("id")) and re.search(r"\s", item["id"]):
                self.error(where, "a processor's id must hold no white space", at=where + ("id",))
            if name == "runtimes" and self.version == 3 and item.get("id") == "*":
                self.error(where, "id * is reserved for sorting by the distance", at=where + ("id",))
            if name == "machines":
                self.fields(item, where, optional=("kind",))
            if self.version >= 2 and name == "conditions" or self.version == 3 and name == "runtimes":
                if type(item.get("listed", True)) is not bool:
                    self.error(where + ("listed",), "expected true or false")
                elif not item.get("listed", True) and _text(item.get("id")):
                    (self.unlisted if name == "conditions" else self.unlisted_runtimes).add(item["id"])
            if name == "views":
                if item.get("id") == "*":
                    self.error(where, "view id * is reserved for why", at=where + ("id",))
                if type(item.get("one_day", False)) is not bool:
                    self.error(where, "one_day must be true or false", at=where + ("one_day",))
                elif item.get("one_day") and _text(item.get("id")):
                    self.one_day.add(item["id"])
            if name == "measures":
                if not isinstance(item.get("unit"), str):
                    self.error(where, "unit must be text", at=where + ("unit",))
                if item.get("better") not in ("low", "high"):
                    self.error(where, "better must be low or high", at=where + ("better",))
                if type(item.get("between", True)) is not bool:
                    self.error(where, "between must be true or false", at=where + ("between",))
                elif not item.get("between", True) and _text(item.get("id")):
                    self.no_order.add(item["id"])
                if problem := digits_error(item):
                    self.error(where, problem, at=where + ("digits",))

    def folds(self, root):
        """A line stands under the usual line of its model, which stands under none."""
        conditions = [(i, item) for i, item in enumerate(self.array(root.get("conditions"), ("conditions",))) if isinstance(item, dict)]
        usual = [item.get("id") for _, item in conditions if "under" not in item]
        for i, item in conditions:
            if "under" in item and not (_text(item["under"]) and item["under"] in usual):
                self.error(("conditions", i, "under"), "expected the id of another condition, one without under")

    def comparisons(self, root):
        ids = self.ids["compares"] = {}
        for i, item in enumerate(self.array(root.get("compares", []), ("compares",))):
            where = ("compares", i)
            if not isinstance(item, dict):
                self.error(where, "expected an object")
                continue
            self.register(item, where, ids)
            self.fields(item, where, ("label",), ("about",))
            path = where + ("runtimes",)
            if i == 0:
                if _text(item.get("id")):
                    self.compare_members[item["id"]] = None
                    first, *others = self.ids["runtimes"] or [None]
                    self.leading[item["id"]] = first, set(others)
                if item.get("runtimes", []) != []:
                    self.error(path, "the first comparison must name no runtimes")
                continue
            members = self.members(item.get("runtimes"), "runtimes", path)
            if members is not None and len(members) > 2:
                self.error(path, "a comparison names two runtimes")
            if _text(item.get("id")) and members is not None:
                self.compare_members[item["id"]] = members
                first = item["runtimes"][0]
                if _text(first) and first in members:
                    self.leading[item["id"]] = first, members - {first}

    def members(self, entries, catalog, where):
        if not isinstance(entries, list) or len(entries) < 2:
            self.error(where, f"expected a list of at least two {catalog}")
            return None
        seen = set()
        for i, key in enumerate(entries):
            path = where + (i,)
            if self.reference(key, catalog, path):
                if key in seen:
                    self.error(path, f"{_name(key)} is listed twice")
                seen.add(key)
        return seen

    def together(self, root):
        seen = {}
        for i, item in enumerate(self.array(root.get("together", []), ("together",))):
            where = ("together", i)
            if not isinstance(item, dict):
                self.error(where, "expected an object")
                continue
            self.register(item, where, seen)
            key = item.get("id")
            if _text(key) and key in self.ids["measures"]:
                self.error(where + ("id",), f"{_name(key)} is already a measure id")
            self.fields(item, where, ("label",))
            self.members(item.get("measures"), "measures", where + ("measures",))

    def widths(self, root):
        seen = set()
        for i, item in enumerate(self.array(root.get("widths", []), ("widths",))):
            where = ("widths", i)
            if not isinstance(item, dict):
                self.error(where, "expected an object")
                continue
            place = tuple(item.get(key) if _text(item.get(key)) else None for key in ("machine", "processor", "task", "measure"))
            for name, key, value in zip(("machines", "processors", "tasks", "measures"), ("machine", "processor", "task", "measure"), place):
                if value not in self.ids[name]:
                    self.error(where + (key,), f"{_name(item.get(key))} is not in {name}")
            if place in seen:
                self.error(where, "this table and measure stand here twice")
            seen.add(place)
            if not (_finite(item.get("percent")) and item["percent"] > 0):
                self.error(where + ("percent",), "expected a number above 0")

    def metadata(self, root):
        if self.version >= 2:
            for field in ("title", "legend"):
                if field in root and not isinstance(root[field], str):
                    self.error((field,), "expected text")
        if not isinstance(root.get("orders", False), bool):
            self.error(("orders",), "expected true or false")
        made = root.get("made")
        if isinstance(made, dict):
            if not _timestamp(made.get("at")):
                self.error(("made", "at"), "expected a timestamp with a date, time and time zone")
            self.fields(made, ("made",), ("source",))
            self.link(made, ("made",))
        else:
            self.error(("made",), "expected an object")
        for key, fields in (("left_out", ("what", "why")), ("notes", ("title", "text")), ("links", ("label",))):
            for i, item in enumerate(self.array(root.get(key, []), (key,))):
                where = (key, i)
                if not isinstance(item, dict):
                    self.error(where, "expected an object")
                    continue
                self.fields(item, where, fields)
                if key == "links" and not _https(item.get("link")):
                    self.error(where + ("link",), "expected an HTTPS URL")
                if key == "links" and "at" in item:
                    at = item["at"]
                    if not isinstance(at, list) or not at or any(at.count(x) > 1 or x not in ("model", "command") for x in at):
                        self.error(where + ("at",), "expected model, command or both, each once")
                if key == "notes" and "table" in item:
                    if not self.note_table(item["table"]):
                        self.error(where + ("table",), "expected kind, a list of texts, and one_day, true or false, or machine, a list of texts, with or without these")
                if key == "left_out":
                    self.source(item, where)
                    if self.version >= 2:
                        for field in ("machine", "processor", "task", "model", "runtime"):
                            if field in item:
                                self.reference(item[field], field + "s", where + (field,))
                        count = item.get("launches", 0)
                        if type(count) is not int or not _finite(count):
                            self.error(where + ("launches",), "expected a nonnegative integer")

    def positive(self, entry, field, where):
        if field in entry and (type(entry[field]) is not int or entry[field] <= 0):
            self.error(where + (field,), "expected a positive integer")

    def value(self, value, where):
        if not isinstance(value, dict):
            self.error(where, "expected an object with a numeric v")
            return
        self.fields(value, where, optional=("how",))
        for field in ("runs", "passes"):
            self.positive(value, field, where)
        if ("low" in value) != ("high" in value):
            self.error(where, "a range needs both low and high")
        valid = {}
        for key in ("v", "low", "high"):
            if key != "v" and key not in value:
                continue
            if self.version == 3 and key != "v" and value[key] is None:
                valid[key] = None
            elif _finite(value.get(key)):
                valid[key] = value[key]
            else:
                self.error(where + (key,), "expected a finite, nonnegative number")
        if "low" in valid and "high" in valid:
            low, high = valid["low"], valid["high"]
            if low is not None and high is not None and low > high:
                self.error(where, "low is greater than high", at=where + ("low",))
            elif value.get("how") != "estimate" and "v" in valid and (          # an estimate is worked out in another way than its ends
                    (low is not None and valid["v"] < low) or (high is not None and valid["v"] > high)):
                self.error(where, "v lies outside the range from low to high", at=where + ("v",))

    def details(self, number, where):
        draft = number.get("draft")
        if isinstance(draft, dict):
            self.fields(draft, where + ("draft",), optional=("name",))
            self.link(draft, where + ("draft",))
        elif draft is not None and not isinstance(draft, str):
            self.error(where + ("draft",), "expected text, an object or null")
        if "sources" in number:
            for i, source in enumerate(self.array(number["sources"], where + ("sources",))):
                if not _https(source):
                    self.error(where + ("sources", i), "expected an HTTPS URL")
        if "known" in number:
            for field, origin in self.obj(number["known"], where + ("known",)).items():
                if not _text(origin):
                    self.error(where + ("known", field), "expected nonempty text")

    def number(self, key, number):
        where = ("numbers", key)
        if not isinstance(key, str) or not re.fullmatch(r"0|-?[1-9][0-9]*", key):
            self.error(where, "number id must be a decimal integer written as a string")
        elif abs(int(key)) >= 2 ** 53:
            self.error(where, "number id must be below 2 to the power of 53")
        if not isinstance(number, dict):
            self.error(where, "expected an object")
            return
        self.reference(number.get("runtime"), "runtimes", where + ("runtime",))
        self.days[key] = self.day(number.get("day"), where + ("day",))
        if "began" in number:
            self.day(number["began"], where + ("began",))
        self.fields(number, where, ("release", "label") if "label" in number else ("release",), ("session", "answers"))
        if self.version < 3 or number.get("command") is not None:
            self.fields(number, where, optional=("command",))
        if self.version == 3 and "words" in number:
            self.strings(number["words"], where + ("words",))
        self.source(number, where)
        for field in ("runs", "context"):
            self.positive(number, field, where)
        if "file" in number:
            file = number["file"]
            if isinstance(file, dict):
                self.fields(file, where + ("file",), ("name",), ("mark", "bits"))
                self.link(file, where + ("file",))
            else:
                self.error(where + ("file",), "expected an object")
        if self.version >= 2:
            self.details(number, where)
        if "settings" in number:
            self.obj(number["settings"], where + ("settings",))
        if "notes" in number:
            self.strings(number["notes"], where + ("notes",))
        values = self.obj(number.get("values"), where + ("values",))
        if number.get("values") == {}:
            self.error(where + ("values",), "expected at least one measurement")
        for measure, value in values.items():
            path = where + ("values", measure)
            self.reference(measure, "measures", path)
            self.value(value, path)
        if "uncoloured" in number:
            self.uncoloured(number["uncoloured"], where + ("uncoloured",))

    def uncoloured(self, reasons, where):
        """A number without colour has at least one reason, each given once."""
        reasons = self.array(reasons, where)
        allowed = ("answers", "unchecked", "passes", "estimate")
        if not reasons or any(reason not in allowed for reason in reasons) or len(reasons) != len(set(reasons)):
            self.error(where, "expected answers, unchecked, passes or estimate, one at least and each once")

    def number_refs(self, refs, where, newest_first=False):
        seen = set()
        previous = None
        for i, ref in enumerate(self.array(refs, where)):
            path = where + (i,)
            key = _number_id(ref)
            if key is None:
                self.error(path, "expected an integer number id")
                continue
            if key in seen:
                self.error(path, f"number {key} is listed twice")
                continue
            seen.add(key)
            day = self.days.get(key)
            if newest_first and day is not None:
                if previous is not None and day > previous:
                    self.error(path, f"number {key} is newer than the preceding number, put newest first")
                previous = day
            yield path, key

    def cell_numbers(self, cell, runtime, where):
        # Contract 2 separates the display order of all from the order of history.
        all_ids = set()
        for path, key in self.number_refs([] if cell.get("all") is None else cell["all"], where + ("all",), newest_first=(self.version == 1)):          # a cell without a number may have no list
            all_ids.add(key)
            self.used.add(key)
            if key not in self.numbers:
                self.error(path, f"number {key} does not exist")
                continue
            number = self.numbers[key]
            owner = number.get("runtime") if isinstance(number, dict) else None
            if _text(owner) and owner != runtime:
                self.error(path, f"number {key} belongs to runtime {_name(owner)}")
        for field in ("history", "memory_history"):
            if self.version < 2 or field not in cell:
                continue
            releases = set()
            for path, key in self.number_refs(cell[field], where + (field,)):
                if key not in all_ids:
                    self.error(path, f"number {key} is outside all")
                    continue
                number = self.numbers.get(key)
                release = number.get("release") if isinstance(number, dict) else None
                if _text(release):
                    if release in releases:
                        self.error(path, f"release {_name(release)} is listed twice")
                    releases.add(release)
        return all_ids

    def shown(self, ref, measure, all_ids, row_day, where):
        key = _number_id(ref)
        if key is None:
            self.error(where, f"{_name(measure)} must name a number by its integer id")
            return
        if key not in all_ids:
            problem = "is outside all" if key in self.numbers else "does not exist"
            self.error(where, f"{_name(measure)} names number {key}, which {problem}")
        number = self.numbers.get(key)
        if not isinstance(number, dict):
            return
        values = number.get("values")
        if isinstance(values, dict) and measure not in values:
            self.error(where, f"{_name(measure)} names number {key}, which has no value for it")
        day = self.days.get(key)
        if row_day and day and day != row_day:
            self.error(where, f"{_name(measure)} names number {key} from {day}, but the row's day is {row_day}")

    def cell(self, cell, runtime, row_days, withheld, where):
        if not isinstance(cell, dict):
            self.error(where, "expected a cell object")
            return set()
        all_ids = self.cell_numbers(cell, runtime, where)
        show = self.obj(cell.get("show", {}), where + ("show",))
        why = self.obj(cell.get("why", {}), where + ("why",))
        for view, reason in why.items():
            path = where + ("why", view)
            if view != "*":
                self.reference(view, "views", path)
            if self.version == 3 and isinstance(reason, dict):
                measures = self.ids["measures"]
                for measure, sentence in reason.items():
                    if measure not in measures:
                        self.reference(measure, "measures", path + (measure,))
                    if not _text(sentence):
                        self.error(path + (measure,), "expected a nonempty explanation")
            elif not _text(reason):
                self.error(path, "expected a nonempty explanation")
        for view, choices in show.items():
            path = where + ("show", view)
            self.reference(view, "views", path)
            if self.version >= 2 and view in self.one_day and view not in row_days and choices:
                self.error(path, "cannot show numbers without a row day")
            for measure, ref in self.obj(choices, path).items():
                place = path + (measure,)
                if self.reference(measure, "measures", place):
                    self.shown(ref, measure, all_ids, row_days.get(view), place)
        if isinstance(cell.get("show", {}), dict) and isinstance(cell.get("why", {}), dict):
            self.gaps(show, why, withheld, where)
        self.best(cell.get("best", {}), show, where + ("best",))
        if self.version >= 2 and "best_in" in cell:
            path = where + ("best_in",)
            for compare, marks in self.obj(cell["best_in"], path).items():
                place = path + (compare,)
                if not self.reference(compare, "compares", place):
                    continue
                if compare not in self.compare_members:  # Already reported a malformed list.
                    continue
                members = self.compare_members[compare]
                if members is None:
                    self.error(place, "use best for the first comparison")
                elif runtime not in members:
                    self.error(place, f"comparison does not include runtime {_name(runtime)}")
                self.best(marks, show, place)
        self.beside(cell.get("beside", {}), where + ("beside",), all_ids)
        for compare, by_view in self.obj(cell.get("beside_in", {}), where + ("beside_in",)).items():
            path = where + ("beside_in", compare)
            if self.reference(compare, "compares", path) and compare in self.compare_members:
                members = self.compare_members[compare]
                if members is None:
                    self.error(path, "use beside for the first comparison")
                elif runtime not in members:
                    self.error(path, f"comparison does not include runtime {_name(runtime)}")
                self.beside(by_view, path, all_ids)
        return all_ids

    def labelled(self, note, where):
        """Require a nonempty list of unique labels for the note about bit width inferred from labels. Reject labels on other notes."""
        text, given = (note.get("text"), "labels" in note) if isinstance(note, dict) else (note, False)
        if (text in [LABELLED, *(f"{label}: {LABELLED}" for label in self.labels)]) != given:
            self.error(where + ("labels",), f"expected with {LABELLED!r}, and with no other word")
        elif given:
            labels = note["labels"]
            if not isinstance(labels, list) or not labels or not all(map(_text, labels)) or len(set(labels)) < len(labels):
                self.error(where + ("labels",), "expected a list of nonempty texts, each once")
            elif note.get("head") is not True or note.get("letter") is not True:
                self.error(where + ("labels",), "expected only where head and letter are true")

    def beside(self, by_view, where, all_ids):
        """The words beside a number, view by view."""
        for view, notes in self.obj(by_view, where).items():
            path = where + (view,)
            self.reference(view, "views", path)
            self.once([(note.get("text"), note.get("measure")) if isinstance(note, dict) else (note, None) for note in self.array(notes, path)], path)
            for i, note in enumerate(self.array(notes, path)):
                self.labelled(note, path + (i,))
                if isinstance(note, dict):
                    self.fields(note, path + (i,), ("text",))
                    for place in ("head", "details"):
                        if place in note and not isinstance(note[place], bool):
                            self.error(path + (i, place), "expected true or false")
                    if note.get("head") is True and note.get("details") is True:
                        self.error(path + (i, "details"), "a word stands in the head or in the details, not in both")
                    if "letter" in note and (note["letter"] is not True or note.get("head") is not True):
                        self.error(path + (i, "letter"), "expected true with head set to true")
                    if "ground" in note:
                        self.fields(note, path + (i,), ("ground",))
                        if note.get("head") is not True:
                            self.error(path + (i, "ground"), "only a word of the head has a ground")
                    if "number" in note:       # the set of runs that the word is about
                        self.shown(note["number"], note.get("measure"), all_ids, None, path + (i, "number"))
                    if "short" in note:
                        if not _text(note["short"]):
                            self.error(path + (i, "short"), "expected nonempty text")
                        if note.get("head") is not True:
                            self.error(path + (i, "short"), "only a word of the head has a short form")
                        for label in self.labels:
                            if str(note.get("text")).startswith(label + ": ") and not str(note["short"]).startswith(label + ": "):
                                self.error(path + (i, "short"), f"expected to begin with {label}: , as the text does")
                    if "holds" in note:
                        self.holds(note, path + (i, "holds"))
                    if "measure" in note or True not in (note.get("head"), note.get("details")) and "holds" not in note:          # a word with a place may belong to every measure
                        self.reference(note.get("measure"), "measures", path + (i, "measure"))
                elif not _text(note):
                    self.error(path + (i,), "expected nonempty text")

    def holds(self, note, where):
        """The measures for which a word keeps an order or a green back: some of the view's, in their order, each once."""
        held, order = note["holds"], list(self.ids["measures"])
        if not isinstance(held, list) or not held or any(not isinstance(m, str) or m not in order for m in held):
            return self.error(where, "expected measures of this view, one at least")
        if held != sorted(set(held), key=order.index):
            self.error(where, "expected each measure once, in the order of measures")
        if "measure" in note and held != [note["measure"]]:
            self.error(where, "expected the measure of its word alone")
        if note.get("details") is True:
            self.error(where, "a word for the details alone keeps nothing back")

    def gaps(self, show, why, withheld, where):
        # A sentence covers all measures. Invalid reasons have already been
        # reported and should not cause an error for every missing measure.
        fallback = why.get("*", {})
        if "*" in why and (self.version < 3 or not isinstance(fallback, dict)):
            return
        measures = self.ids["measures"]
        if fallback:
            measures = [key for key in measures if key not in fallback]
        for view in self.ids["views"]:
            if view in withheld:
                continue
            reasons = why.get(view, {})
            if view in why and (self.version < 3 or not isinstance(reasons, dict)):
                continue
            choices = show.get(view, {})
            if not isinstance(choices, dict):
                continue
            for measure in measures:
                if measure not in choices and measure not in reasons:
                    self.error(where + ("show", view, measure),
                               f"{_name(measure)} has neither a shown number nor a reason in why",
                               at=where + ("why", view, measure))

    def best(self, by_view, show, where):
        for view, marks in self.obj(by_view, where).items():
            path = where + (view,)
            self.reference(view, "views", path)
            choices = show.get(view, {})
            seen = set()
            for i, measure in enumerate(self.array(marks, path)):
                place = path + (i,)
                if not self.reference(measure, "measures", place):
                    continue
                if measure in seen:
                    self.error(place, f"{_name(measure)} is listed twice")
                elif measure in self.no_order:
                    self.error(place, f"{_name(measure)} has no order between two runtimes")
                elif isinstance(choices, dict) and measure not in choices:
                    self.error(place, f"{_name(measure)} has no shown number")
                seen.add(measure)

    @staticmethod
    def note_table(table):
        """A note for single machines needs no kind and no one_day. Without machine it needs both."""
        named = isinstance(table, dict) and ("machine" in table or {"kind", "one_day"} <= table.keys())
        return named and type(table.get("one_day", False)) is bool and all(
            isinstance(table[k], list) and table[k] and all(map(_text, table[k])) for k in ("machine", "kind") if k in table)

    def one_day_view(self, view, path):
        if self.reference(view, "views", path) and view not in self.one_day:
            self.error(path, f"{_name(view)} is not a one_day view")

    def row_days(self, row, where):
        value = row.get("day")
        path = where + ("day",)
        if self.version == 3 and isinstance(value, dict):
            days = {}
            for view, day in value.items():
                self.one_day_view(view, path + (view,))
                if day is None:
                    continue
                parsed = self.day(day, path + (view,))
                if view in self.one_day:
                    days[view] = parsed
            return days
        if "day" not in row and (self.version >= 2 or not self.one_day):
            return {}
        if self.version >= 2 and value is None:
            return {}
        parsed = self.day(value, path)
        # In contract 3, report an invalid date at its field only. An absent
        # date is diagnosed at each selection that would need one.
        return dict.fromkeys(self.one_day, parsed) if parsed or self.version == 3 else {}

    def coverage(self, row, where):
        for view, counts in self.obj(row.get("coverage", {}), where + ("coverage",)).items():
            path = where + ("coverage", view)
            self.one_day_view(view, path)
            if not isinstance(counts, list) or len(counts) != 2:
                self.error(path, "expected a list of two counts")
            elif any(type(n) is not int or not _finite(n) for n in counts):
                self.error(path, "expected two nonnegative integers")
            elif counts[0] > counts[1]:
                self.error(path, "the first count exceeds the second")
            elif view in self.one_day:
                cells = [c for runtime, c in self.obj(row.get("cells"), where + ("cells",)).items()
                         if isinstance(c, dict) and runtime not in self.unlisted_runtimes]
                true = [sum(bool(isinstance(c.get("show"), dict) and c["show"].get(view)) for c in cells),
                        sum(bool(c.get("all")) for c in cells)]
                if counts != true:
                    self.error(path, "the line shows numbers of {} of {} runtimes".format(*true))

    def withheld(self, root):
        by_row, counts = {}, {}
        rows = root.get("rows")
        known = {str(r.get("id")) for r in rows if isinstance(r, dict)} if isinstance(rows, list) else None
        made = _at(root, "made", "at")
        today = calendar_day(made[:10]) if isinstance(made, str) else None
        for i, entry in enumerate(self.array(root.get("withheld", []), ("withheld",))):
            where = ("withheld", i)
            if not isinstance(entry, dict):
                self.error(where, "expected an object")
                continue
            row, view = entry.get("row"), entry.get("view")
            self.fields(entry, where, ("row",))
            since = self.day(entry.get("since"), where + ("since",))
            if since and today and since > today:
                self.error(where + ("since",), f"later than the page's day {today}")
            if not self.reference(view, "views", where + ("view",)):
                view = None          # the row is still looked for
            if not _text(row):
                continue
            views = by_row.setdefault(row, {})
            if view is None:
                views[None, where] = where          # each such entry is told by itself
                continue
            if view in views:
                self.error(where, f"row {_name(row)} is already withheld in view {_name(view)}")
                continue
            views[view] = where
            if known is None or row in known:
                counts[view] = counts.get(view, 0) + 1

        totals = root.get("withheld_of", {})
        if not isinstance(totals, dict):
            self.error(("withheld_of",), "expected an object")
            totals = dict.fromkeys(counts)
        for view, total in totals.items():
            path = ("withheld_of", view)
            self.reference(view, "views", path)
            if total is None and totals is not root.get("withheld_of"):
                continue
            rows = [r for r in root["rows"] if isinstance(r, dict)] if isinstance(root.get("rows"), list) else []
            least = counts.get(view, 0) + sum(any(_at(c, "show", view) for c in r["cells"].values()) for r in rows
                                              if isinstance(r.get("cells"), dict) and view not in by_row.get(str(r.get("id")), {}))
            if type(total) is not int or not _finite(total):
                self.error(path, "expected a nonnegative integer")
            elif not least <= total <= len(rows):
                self.error(path, f"expected {least} to {len(rows)}: the rows withheld and those with a number, at most every row")
        said = set()
        for i, part in enumerate(self.array(root.get("withheld_parts", []), ("withheld_parts",))):
            path = ("withheld_parts", i)
            if not isinstance(part, dict):
                self.error(path, "expected an object")
                continue
            of, view = part.get("of"), part.get("view")
            if of not in ("totals", "list"):
                self.error(path + ("of",), "expected totals or list")
                of = None
            if self.reference(view, "views", path + ("view",)) and of:
                if (of, view) in said:
                    self.error(path, f"{of} is already named for view {_name(view)}")
                said.add((of, view))
        for view in counts:
            if view not in totals:
                self.error(("withheld_of", view), "missing row count for this view")
        return by_row

    def rows(self, root):
        ids = self.ids["rows"] = {}
        withheld = self.withheld(root)
        combinations = {}
        for i, row in enumerate(self.array(root.get("rows"), ("rows",))):
            if not isinstance(row, dict):
                self.error(("rows", i), "expected an object")
                continue
            where = ("rows", i)
            self.register(row, where, ids)
            if "," in str(row.get("id")):
                self.error(where, "a line's id must hold no comma", at=where + ("id",))
            key = tuple(row.get(field) for field in DIMENSIONS)
            for field, value in zip(DIMENSIONS, key):
                self.reference(value, field + "s", where + (field,))
            if all(map(_text, key)):
                if key in combinations:
                    self.error(where, f"same machine, processor, task, model and condition as rows[{combinations[key]}]")
                else:
                    combinations[key] = i
            days = self.row_days(row, where)
            if self.version == 3:
                self.coverage(row, where)
            for compare, views in self.obj(row.get("refused", {}), where + ("refused",)).items():
                path = where + ("refused", compare)
                self.reference(compare, "compares", path)
                for view, measures in self.obj(views, path).items():
                    self.reference(view, "views", path + (view,))
                    for measure, reasons in self.obj(measures, path + (view,)).items():
                        place = path + (view, measure)
                        self.reference(measure, "measures", place)
                        self.strings(reasons, place)
                        self.once(reasons if isinstance(reasons, list) else (), place)
                        if measure in self.no_order:
                            self.error(place, f"{_name(measure)} has no order between two runtimes")
                        if reasons == []:
                            self.error(place, "expected at least one reason")
                        if _at(row, "gap", compare, view, measure) is not None:
                            self.error(place, "a distance stands here already")
            if self.version >= 2:
                for field in ("open", "undecided"):
                    for view, sentences in self.obj(row.get(field, {}), where + (field,)).items():
                        path = where + (field, view)
                        self.reference(view, "views", path)
                        self.strings(sentences, path)
            by_runtime = {}
            if self.version >= 2 and _text(row.get("id")):
                self.row_cells[row["id"]] = by_runtime
            cells = self.obj(row.get("cells"), where + ("cells",))
            hidden = withheld.get(row["id"], {}) if _text(row.get("id")) else {}
            for view, path in hidden.items():
                if any(_at(cell, "show", view) for cell in cells.values()):
                    self.error(path, f"row {_name(row['id'])} still shows a number in view {_name(view)}")
            for runtime, cell in cells.items():
                path = where + ("cells", runtime)
                self.reference(runtime, "runtimes", path)
                by_runtime[runtime] = self.cell(cell, runtime, days, hidden, path)
                if _text(row.get("condition")) and row["condition"] in self.unlisted and _winner(cell):
                    self.error(path, "a line that is compared with nothing has a best number")
                elif runtime in self.unlisted_runtimes and _winner(cell):
                    self.error(path, "a runtime that is compared with nothing has a best number")
        for row, views in withheld.items():
            for path in views.values():
                if row not in ids:
                    self.error(path + ("row",), f"{_name(row)} is no row of the table")

    def replacements(self, rows):
        machines = {key: self.root["machines"][path[1]] for key, path in self.ids["machines"].items()}
        earlier = {key: item["behind"] for key, item in machines.items() if "behind" in item}
        if not earlier:
            return {}
        present = {row["machine"] for row in rows if isinstance(row, dict) and _text(row.get("machine"))}
        valid = {}
        for old, new in earlier.items():
            where = self.ids["machines"][old] + ("behind",)
            if not _text(new) or new not in machines:
                self.error(where, f"machine {_name(old)} names an unknown machine {_name(new)}")
            elif new == old:
                self.error(where, f"machine {_name(old)} cannot replace itself")
            elif new in earlier:
                self.error(where, f"machine {_name(old)} names {_name(new)}, which has behind itself")
            elif new not in present:
                self.error(where, f"machine {_name(old)} names {_name(new)}, which has no row")
            else:
                valid[old] = new
        return valid

    def missing_tables(self, earlier, rows):
        if not earlier:
            return
        tables, measured = _presence(rows)

        def order(*catalogs):
            # The registration paths already contain the positions in the lists.
            return lambda keys: tuple(self.ids[name].get(key, ()) for name, key in zip(catalogs, keys))

        places = ((earlier[old], old, proc, task) for old, proc, task in tables if old in earlier)
        for new, old, processor, task in sorted(places, key=order("machines", "machines", "processors", "tasks")):
            table = new, processor, task
            missing = {pair for pair in tables[old, processor, task] if pair[1:] not in measured.get(table, ())}
            if missing:
                pairs = sorted(missing, key=order("views", "models", "runtimes"))
                yield [(*table, old, *pair) for pair in pairs]

    def not_yet(self, root):
        rows = root["rows"] if isinstance(root.get("rows"), list) else []
        earlier = self.replacements(rows)
        expected = self.missing_tables(earlier, rows)
        entries = self.array(root.get("not_yet", []), ("not_yet",))
        if "not_yet" in root and root["not_yet"] == []:
            self.error(("not_yet",), "omit the field when there are no entries")
        # Compare tables separately so splitting one into two is a fault too.
        declared = (_declared(entry, self.ids) for entry in entries)
        for i, (wanted, given) in enumerate(zip_longest(expected, declared)):
            for pair, actual in zip_longest(wanted or (), given or ()):
                if pair != actual:
                    self.error(("not_yet", i), f"expected {_pair_name(pair)}, found {_pair_name(actual)}",
                               at=("not_yet",))
                    return

    def compared(self, row):
        return _text(row.get("condition")) and row["condition"] not in self.unlisted

    def distance(self, row, compare, view, measure, gap, homes):
        """What is wrong with one distance, or None."""
        first, rivals = self.leading[compare]
        percent, to = _at(gap, "pct"), _number_id(_at(gap, "to"))
        if type(percent) not in (int, float) or not _finite(abs(percent)) or to is None:
            return "expected pct, a finite number, and to, a number's integer id"
        if measure in self.no_order:
            return "this measure has no order between two runtimes"
        if first in self.unlisted_runtimes or not self.compared(row):
            return "a distance where nothing is compared"
        rival = _at(self.numbers, to, "runtime")
        if not _text(rival) or rival not in rivals or rival in self.unlisted_runtimes:
            return f"number {to} is of no other runtime of this comparison"
        own = _number_id(_at(row, "cells", first, "show", view, measure))
        a, b = (_at(self.numbers, key, "values", measure, "v") for key in (own, to))
        if not _finite(a):
            return f"{_name(first)} shows no number here"
        if not _finite(b):
            return f"number {to} has no value for this measure"
        if not any(home is row or self.compared(home) and all(home.get(k) == row.get(k) for k in DIMENSIONS[:4])
                   for home in homes.get(to, ())):
            return f"number {to} stands in no line that this one is compared with"
        high = self.root["measures"][self.ids["measures"][measure][1]].get("better") == "high"
        base, change = (b, a - b) if high else (a, b - a)
        if not base:
            return "a distance from zero has no percentage"
        expected = change / base * 100
        if abs(expected - percent) > 0.001 + abs(expected) * 1e-6:       # a percentage comes with seven digits
            return f"the two numbers give {expected:.7g}, not {percent:.7g}"
        return None

    def distances(self, root):
        """How far the first runtime of a comparison stands from its best rival: each percentage is worked out again."""
        rows = [(i, row) for i, row in enumerate(root["rows"] if isinstance(root.get("rows"), list) else []) if isinstance(row, dict)]
        homes = {}                  # the lines in which each number stands
        for _, row in rows:
            cells = self.row_cells.get(row["id"], {}) if _text(row.get("id")) else {}
            for key in set().union(*cells.values()):
                homes.setdefault(key, []).append(row)
        for i, row in rows:
            where = ("rows", i, "gap")
            for compare, views in self.obj(row.get("gap", {}), where).items():
                path = where + (compare,)
                if not self.reference(compare, "compares", path) or compare not in self.leading:
                    continue
                for view, measures in self.obj(views, path).items():
                    self.reference(view, "views", path + (view,))
                    for measure, gap in self.obj(measures, path + (view,)).items():
                        place = path + (view, measure)
                        problem = self.reference(measure, "measures", place) and self.distance(row, compare, view, measure, gap, homes)
                        if problem:
                            self.error(place, problem)

    def release_machines(self, machines, where, taken):
        if not isinstance(machines, list) or not machines:
            return self.error(where, "expected a nonempty list of machines on every entry")
        previous = -1
        for i, machine in enumerate(machines):
            path = where + (i,)
            if not self.reference(machine, "machines", path):
                continue
            position = self.ids["machines"][machine][1]
            if machine in taken:
                self.error(path, "a machine has only one newest release per runtime and program")
            elif position < previous:
                self.error(path, "expected machines in the order of the list")
            previous = position
            taken.add(machine)

    def counted_apart(self, runtime):
        if runtime in self.ids["runtimes"]:
            _, i = self.ids["runtimes"][runtime]
            apart = self.root["runtimes"][i].get("counted_apart")
            if isinstance(apart, list):
                return apart

    def release_program(self, runtime, program, where):
        apart = self.counted_apart(runtime)
        if program and apart is not None and program not in apart:
            self.error(where + ("program",), "expected a program counted apart")

    def releases(self, root):
        """Only the six outcomes of the newest release count toward `of`."""
        six = ("worse", "better", "little", "open", "apart", "alone")
        entries = self.array(root.get("compared", []), ("compared",))
        by_machine = any(isinstance(item, dict) and "machines" in item for item in entries)
        seen, taken = set(), {}
        for i, item in enumerate(entries):
            where = ("compared", i)
            if not isinstance(item, dict):
                self.error(where, "expected an object")
                continue
            self.fields(item, where, ("runtime", "release"))
            runtime, program, release = (item.get(k) for k in ("runtime", "program", "release"))
            self.reference(runtime, "runtimes", where + ("runtime",))
            if "program" in item and not _text(program):
                self.error(where + ("program",), "expected nonempty text")
            elif _text(runtime) and _text(release):
                group = (runtime, program)
                key = (group, release if by_machine else None)
                self.release_program(runtime, program, where)
                if not by_machine and key in seen:
                    self.error(where, "expected one entry for this runtime and program")
                elif key in seen:
                    self.error(where + ("release",), "release listed twice for this runtime and program")
                seen.add(key)
                if by_machine:
                    self.release_machines(item.get("machines"), where + ("machines",), taken.setdefault(group, set()))
            measures = self.obj(item.get("measures"), where + ("measures",))
            if not measures:
                self.error(where + ("measures",), "expected at least one measure")
            for measure, found in measures.items():
                path = where + ("measures", measure)
                self.reference(measure, "measures", path)
                counts = [found.get(k) for k in ("of", *six)] if isinstance(found, dict) else [None]
                if any(type(n) is not int or n < 0 for n in counts):
                    self.error(path, "expected whole numbers from 0 up")
                elif counts[0] != sum(counts[1:]):
                    self.error(path, f"the six add up to {sum(counts[1:])}, not to {counts[0]}")
                if isinstance(found, dict) and "older" in found:
                    if "machines" not in item:
                        self.error(path + ("older",), "older requires machines")
                    elif type(found["older"]) is not int or found["older"] < 0:
                        self.error(path + ("older",), "expected a whole number from 0 up")
                # Subsets describe existing outcomes and do not add to the six counts.
                for field, whole in (("again", "apart"), ("open_worse", "open")):
                    if not isinstance(found, dict) or field not in found:
                        continue
                    n, limit = found[field], found.get(whole)
                    if type(n) is not int or n < 0 or (type(limit) is int and n > limit):
                        self.error(path + (field,), f"expected a whole number from 0 up, no more than {whole}")

    def new_releases(self, root):
        """One entry per place. The first measurement and the move have separate dates."""
        seen = set()
        for i, item in enumerate(self.array(root.get("new_releases", []), ("new_releases",))):
            where = ("new_releases", i)
            if not isinstance(item, dict):
                self.error(where, "expected an object")
                continue
            for key in ("machine", "processor", "runtime"):
                self.reference(item.get(key), key + "s", where + (key,))
            self.fields(item, where, ["release"] + [k for k in ("program", "before") if k in item])
            self.day(item.get("since"), where + ("since",))
            if "regular_since" in item:
                self.day(item["regular_since"], where + ("regular_since",))
            elif "before" in item:
                self.error(where + ("before",), "before requires regular_since")
            place = tuple(item.get(k, "") for k in ("machine", "processor", "runtime", "program"))
            if all(isinstance(k, str) for k in place):
                self.release_program(place[2], place[3], where)
                if place in seen:
                    self.error(where, "place listed twice")
                seen.add(place)

    def unordered(self, root):
        """How many shown numbers of a runtime are of builds that have no place among the releases."""
        seen = set()
        for i, item in enumerate(self.array(root.get("unordered", []), ("unordered",))):
            where = ("unordered", i)
            if not isinstance(item, dict):
                self.error(where, "expected an object")
                continue
            runtime, some, whole = item.get("runtime"), item.get("numbers"), item.get("of")
            if self.reference(runtime, "runtimes", where + ("runtime",)):
                program = item.get("program")
                if "program" in item and not _text(program):
                    self.error(where + ("program",), "expected nonempty text")
                else:
                    self.release_program(runtime, program, where)
                    if (runtime, program) in seen:
                        self.error(where + ("runtime",), f"{_name(runtime)} is listed twice")
                    seen.add((runtime, program))
            if type(some) is not int or type(whole) is not int or not 0 < some <= whole or not _finite(whole):
                self.error(where, "numbers and of must be whole numbers, numbers above 0 and not above of")

    def referenced_cell(self, item, where, required):
        row, runtime = item.get("row"), item.get("runtime")
        valid_row = (required or "row" in item) and self.reference(row, "rows", where + ("row",))
        valid_runtime = (required or "runtime" in item) and self.reference(runtime, "runtimes", where + ("runtime",))
        if valid_row and valid_runtime:
            if runtime in self.row_cells[row]:
                return self.row_cells[row][runtime]
            self.error(where + ("runtime",), f"row {_name(row)} has no cell for {_name(runtime)}")
        return None

    def differences(self, root):
        for i, item in enumerate(self.array(root.get("differs", []), ("differs",))):
            where = ("differs", i)
            if not isinstance(item, dict):
                self.error(where, "expected an object")
                continue
            self.fields(item, where, ("text",))
            self.referenced_cell(item, where, required=False)
            for key in ("measure", "view"):
                if key in item:
                    self.reference(item[key], key + "s", where + (key,))

    def unsettled(self, root, item, where):
        if "changed" not in item or item["changed"] not in ("file", "settings", "unsure", None):
            self.error(where + ("changed",), "expected file, settings, unsure or null")
        if "what" in item:
            self.strings(item["what"], where + ("what",))
        if item.get("way") != "slower":
            self.error(where + ("way",), "expected slower")
        if not _finite(item.get("percent")) or item["percent"] <= 5:
            self.error(where + ("percent",), "expected a finite number above 5")
        else:
            self.percent_fits(root, item, where)

    @staticmethod
    def two_values(root, item):
        """For each end of a change: what the table shows, and what the line prints."""
        for end in ("from", "to"):
            shown = _at(root, "numbers", _number_id(item.get(end)), "values", _text(item.get("measure")) and item["measure"], "v")
            yield shown, item.get(end + "_value", shown)

    def other_values(self, root, item):
        """Does either value used for the change differ from the table value beyond rounding tolerance?"""
        return any(_finite(shown) and _finite(given) and abs(given - shown) > ROUNDED * abs(shown) for shown, given in self.two_values(root, item))

    def percent_fits(self, root, item, where):
        """Check the absolute percentage change against the two values used. Other checks validate the values and their references."""
        old, new = (given for _, given in self.two_values(root, item))
        given = [item[end] for end in ("from_value", "to_value") if end in item]
        whole = len(given) != 1 and all(_finite(x) and x > 0 for x in given) and item.get("from") != item.get("to")
        if not (whole and _finite(old) and _finite(new) and old >= 0 and new >= 0):
            return
        if not old:
            self.error(where + ("percent",), "a change from 0 has no percent")
            return
        ratio = new / old
        if abs(abs(ratio - 1) - item["percent"] / 100) > 2 * ROUNDED * ratio:
            self.error(where + ("percent",), "expected what the two values give")

    def changes(self, root, name):
        for i, item in enumerate(self.array(root.get(name, []), (name,))):
            where = (name, i)
            if not isinstance(item, dict):
                self.error(where, "expected an object")
                continue
            all_ids = self.referenced_cell(item, where, required=True)
            measure = item.get("measure")
            valid_measure = self.reference(measure, "measures", where + ("measure",))
            apart = self.counted_apart(item["runtime"]) if all_ids is not None else None
            groups = set()
            for field in ("from", "to"):
                path = where + (field,)
                key = _number_id(item.get(field))
                if key is None:
                    self.error(path, "expected an integer number id")
                elif all_ids is not None:
                    if key not in all_ids:
                        self.error(path, f"number {key} is outside the cell's all")
                        continue
                    number = self.numbers.get(key)
                    values = number.get("values") if isinstance(number, dict) else None
                    if valid_measure and isinstance(values, dict) and measure not in values:
                        self.error(path, f"number {key} has no value for {_name(measure)}")
                    if apart and isinstance(number, dict):
                        program = number.get("program")
                        groups.add(program if _text(program) and program in apart else None)
            if len(groups) > 1:
                self.error(where, "the two numbers have separate release orders")
            if "from_value" in item or "to_value" in item:
                for field in ("from_value", "to_value"):
                    if field not in item:
                        self.error(where + (field,), "from_value and to_value must be given together")
                    elif not _finite(item[field]) or item[field] <= 0:
                        self.error(where + (field,), "expected a finite number above zero")
            if name == "unsettled":
                self.unsettled(root, item, where)
            else:
                if item.get("way") not in ("slower", "faster"):
                    self.error(where + ("way",), "expected slower or faster")
                if not _finite(item.get("percent")) or item["percent"] <= 0:
                    self.error(where + ("percent",), "expected a finite number above zero")
                else:
                    self.percent_fits(root, item, where)
            if type(item.get("from")) is type(item.get("to")) is int and item["from"] == item["to"]:
                self.error(where + ("to",), "expected a different number from the earlier one")
            for field in ("word", "variant"):
                if field in item:
                    self.fields(item, where, (field,))
            clocks = ("engine", "launches") if name == "changes" else ("engine",)
            if item.get("clock", "engine") not in clocks:
                self.error(where + ("clock",), "expected " + " or ".join(f'"{x}"' for x in clocks) + ", or no field")
            elif self.other_values(root, item) != ("clock" in item):
                self.error(where + ("clock",), "expected a clock for values that are not those of the table, and for no others")
            if item.get("why") is not None and not _text(item["why"]):
                self.error(where + ("why",), "expected nonempty text or null")
            for field in ("shown", "in_turns"):
                if type(item.get(field, True)) is not bool:
                    self.error(where + (field,), "expected true or false")

    def check(self):
        root = self.root
        if not isinstance(root, dict):
            return ["view: expected an object"]
        if type(root.get("contract")) is not int or root["contract"] not in (1, 2, 3):
            self.error(("contract",), "expected the integer 1, 2 or 3")
        else:
            self.version = root["contract"]
        for name in CATALOGS:
            self.catalog(root, name)
        if self.version >= 2:
            self.comparisons(root)
        if self.version == 3:
            self.folds(root)
            self.together(root)
            self.widths(root)
        self.metadata(root)
        self.numbers = self.obj(root.get("numbers"), ("numbers",))
        for key, number in self.numbers.items():
            self.number(key, number)
        self.rows(root)
        if self.version >= 2:
            self.changes(root, "changes")
            self.changes(root, "unsettled")
        self.not_yet(root)
        if self.version == 3:
            self.distances(root)
            self.differences(root)
            self.unordered(root)
            self.releases(root)
            self.new_releases(root)
        for key in self.numbers:
            if key not in self.used:
                self.error(("numbers", key), "no cell names this number in all")
        return [message for _, message in sorted(self.errors, key=lambda error: error[0])]


def faults(view, *, located=False):
    """Return all contract violations in a decoded JSON document."""
    check = _Check(view)
    errors = check.check()
    return check.findings if located and isinstance(view, dict) else errors


def read(stream):
    """Catch repeated keys before the JSON decoder silently overwrites them."""
    repeated = {}

    def collect(pairs):
        obj = dict(pairs)
        if len(obj) < len(pairs):
            seen = set()
            for key, _ in pairs:
                if key in seen:
                    repeated.setdefault(id(obj), []).append(key)
                seen.add(key)
        return obj

    view = json.load(stream, object_pairs_hook=collect)
    errors = []
    if repeated:
        pending = [("view", view)]
        while pending:
            path, item = pending.pop()
            if isinstance(item, dict):
                for key in repeated.get(id(item), ()):
                    errors.append(f"{path}: duplicate key {_name(key)}")
                pending.extend((f"{path}.{_name(k)}", v) for k, v in reversed(item.items()))
            elif isinstance(item, list):
                pending.extend((f"{path}[{i}]", item[i]) for i in reversed(range(len(item))))
    return view, errors


def main(argv):
    if len(argv) != 1:
        print("Usage: python3 page/contract.py view.json", file=sys.stderr)
        return 2
    try:
        with open(argv[0], encoding="utf-8") as stream:
            view, errors = read(stream)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"{argv[0]}: cannot read JSON ({exc})", file=sys.stderr)
        return 2
    errors.extend(faults(view))
    for message in errors:
        print(message)
    return 2 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
