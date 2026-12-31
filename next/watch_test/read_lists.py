"""Supply a minimal list reader for watch tests when next/read_lists.py is missing."""
import json
from pathlib import Path


class BrokenList(ValueError):
    pass


def read(*folders):
    lists = {}
    for folder in folders or [Path(__file__).parents[1] / "lists"]:
        for path in sorted(Path(folder).glob("*.jsonl")):
            entries = lists.setdefault(path.stem, {})
            seen = set()
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                try:
                    item = json.loads(line)
                    key = (item["machine"], item["processor"], item["measure"]) if path.stem == "swings" else item["id"]
                    if key in seen:
                        raise ValueError("duplicate key")
                except (KeyError, TypeError, ValueError) as exc:
                    raise BrokenList(f"{path}:{i}: {exc}") from exc
                seen.add(key)
                if item.get("out") is True:
                    entries.pop(key, None)
                else:
                    entries[key] = item
    return lists
