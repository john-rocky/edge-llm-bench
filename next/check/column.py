"""List reader adapter and strict launch/document JSON helpers."""
import gzip
import json
import re
from next import read_lists

KEYS = dict(words="text", answers="mark", sets="set", releases="runtime release", packages="runtime release", usuals="fact runtime machine",
            reasons="machine processor runtime model", widths="machine processor measure task",
            allowances="fact runtime machine processor measure", short_names="runtime release", platforms="machine setting")
encode = json.JSONEncoder(sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode

def unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("repeated JSON key")
    return result

def invalid(value):
    raise ValueError(f"{value} is not JSON")

def lines(path, whole=False):
    with (gzip.open(path,"rt",encoding="utf8") if path.suffix == ".gz" else path.open(encoding="utf8")) as stream:
        for i, line in enumerate([stream.read()] if whole else stream, 1):
            if line.strip():
                try:
                    row = json.loads(line, object_pairs_hook=unique, parse_constant=invalid)
                    if not isinstance(row,dict):
                        raise ValueError("expected a JSON object")
                    yield i,row
                except ValueError as e:
                    raise ValueError(f"{path.name}, line {i}, {e}") from e

def entries(name,rows):
    if not hasattr(rows,"items"):
        return rows
    fields = KEYS.get(name,"id").split()
    return (dict(zip(["id"] if name == "allowances" and isinstance(k,str) else fields,
                     k if isinstance(k,tuple) else [k])) | row for k,row in rows.items())

def location(message):
    # Avoid echoing the workspace/home directory in a public diagnosis.
    return re.sub(r"^.*[/\\]([^/\\]+[.]jsonl?):([0-9]+):", r"\1, line \2:",
                  message, flags=re.MULTILINE)


def read(*folders):
    if len(folders) == 1 and isinstance(folders[0], read_lists.Lists):
        return folders[0]
    if not folders or not hasattr(folders[0], "items"):
        try:
            result = read_lists.read(*folders)
        except read_lists.BrokenList as error:
            raise ValueError(location(str(error))) from error
        if result.faults:
            raise ValueError(location(result.faults[0]))
        return result
    # The in-memory API also accepts ordered rows (small synthetic fixtures).
    # Index them for the reader without writing temporary list directories.
    result, locations = {}, {}
    for folder in folders:
        seen = set()
        sources = ((name.removesuffix(".jsonl"), name, enumerate(entries(name,rows),1))
                   for name,rows in folder.items())
        for name, path, rows in sources:
            target = result.setdefault(name, {})
            for i, row in rows:
                fields = KEYS.get(name,"id").split()
                if name == "short_names" and "program" in row: fields.append("program")
                key = tuple(row.get(k,"*") for k in fields)
                key = key[0] if len(key)==1 else key
                # An explicit id replaces the composite key. Accept pre-id
                # fixtures by their old key, preserving the order of both forms.
                if name == "allowances" and "id" in row:
                    key = row["id"]
                locations[name,key] = f"{path}, line {i}"
                if (name, key) in seen:
                    raise ValueError(f"{path}, line {i} repeats {key}")
                seen.add((name, key))
                if row.get("out") is True:
                    target.pop(key, None)
                else:
                    target[key] = {"apart":True, **row} if name == "facts" else row
    if "facts" in result:
        for k,c in result.get("columns",{}).items():
            unknown = c["when"].keys() - result["facts"].keys()
            if unknown:
                raise ValueError(f"{locations['columns',k]} undefined column facts {sorted(unknown)}")
    marks = {}
    for k,f in result.get("files",{}).items():
        for mark in [f.get("mark"), *(f.get("also") or [])]:
            if mark and marks.setdefault(mark,k) != k:
                raise ValueError(f"{locations['files',k]} repeats file mark {mark}")
    return result

def word(v):
    return "not told" if v is None else v if isinstance(v, str) else encode(v)


def column_of(lists, conditions, runtime=None, machine=None):
    if any(isinstance(lists.get(k), list) for k in ("columns", "facts", "usuals")):
        lists = read(lists)
    return read_lists.column_of(lists, conditions, runtime, machine)


def row_name(coords, column):
    """The address of a row: made from what it holds, never from its place."""
    return read_lists.row_id(*coords[:4], column.facts)


def catalog(lists, numbers):
    """Every line of the list and every column that a number stands in, in the reader's order.

    A "*" gives each value a column of its own, with the value in its id.
    """
    named = lists.get("columns", {})
    entries = {k:read_lists.Column(k, v["label"], True, v["when"]) for k,v in named.items()}
    entries.update((n.col.id, n.col) for n in numbers)
    return {c.id:dict(named.get(c.id, {}), id=c.id, label=c.label, listed=c.listed,
                      when={k:v for k,v in c.facts.items() if v is not None})
            for c in read_lists.columns_in_order(lists, entries.values())}
