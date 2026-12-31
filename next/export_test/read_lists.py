"""Test double for the parts of read_lists used by export."""
import json
import os
from collections import namedtuple
from pathlib import Path

Column = namedtuple("Column", "id label listed facts")
KEYS = {"usuals": ("fact", "runtime", "machine")}


def read(*folders):
    lists = {}
    for folder in folders or (Path(__file__).parent.parent / "lists", os.getenv("BENCH_MINE", "mine/lists")):
        for path in sorted(Path(folder).glob("*.jsonl")):
            table = lists.setdefault(path.stem, {})
            seen = set()
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                try:
                    item = json.loads(line)
                    key = tuple(item[k] for k in KEYS[path.stem]) if path.stem in KEYS else item["id"]
                except (KeyError, ValueError, TypeError) as error:
                    raise ValueError(f"{path}:{n}: {error}") from error
                if key in seen:
                    raise ValueError(f"{path}:{n}: duplicate key")
                seen.add(key)
                if item.get("out"):
                    table.pop(key, None)
                else:
                    table[key] = item
    return lists


def column_of(lists, conditions, runtime=None, machine=None):
    facts = {}
    definitions = lists.get("facts", {})
    for key in sorted(conditions.keys() | definitions.keys()):
        definition = definitions.get(key)
        if definition is None:
            facts[key] = conditions[key]
            continue
        if not definition["apart"]:
            continue
        rule = next((lists["usuals"][k] for k in ((key, runtime, machine), (key, runtime, "*"),
                     (key, "*", machine), (key, "*", "*")) if k in lists.get("usuals", {})), definition)
        usual = rule.get("usual", [])
        value = conditions.get(key, "not told")
        if key not in conditions and "usual" in rule:
            continue
        if value != "usual" and value not in (usual if isinstance(usual, list) else [usual]):
            facts[key] = value
    for column in sorted(lists.get("columns", {}).values(), key=lambda c: list(c["when"].values()).count("*")):
        when = column["when"]
        if facts.keys() == when.keys() and all(v != "not told" and when[k] in ("*", v) for k, v in facts.items()):
            return Column(column["id"], column["label"], True, facts)
    words = json.dumps(facts, sort_keys=True)
    return Column(words, words, False, facts)
