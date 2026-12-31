"""Write the large sample to standard output, using sample 5 as a template."""

import json
import sys
from copy import deepcopy
from pathlib import Path


def generate(model_count=200, runtime_count=8):
    data = json.loads(Path(__file__).with_name("05-runtime.json").read_text(encoding="utf-8"))
    template = data["rows"].pop()
    record = data["numbers"].pop("1")
    data["models"] = [{"id": f"finch-{i}", "label": f"Finch {i:03d}"}
                      for i in range(1, model_count + 1)]
    data["conditions"].append({"id": "8bit", "label": "8 bit"})
    data["runtimes"] = [{"id": f"engine-{j}", "label": f"Engine {j}"} for j in range(1, runtime_count + 1)]

    for i, model in enumerate(data["models"]):
        for condition in data["conditions"]:
            cells = {}
            bits = condition["id"][0]
            row = dict(template, id=f"r{len(data['rows']) + 1}", model=model["id"],
                       condition=condition["id"], cells=cells)
            data["rows"].append(row)
            for j, engine in enumerate(data["runtimes"], 1):
                key = len(data["numbers"]) + 1
                runtime = engine["id"]
                cells[runtime] = {
                    "all": [key],
                    "show": {v["id"]: {"decode_tps": key} for v in data["views"]},
                }
                value = 20 + j + i % 30 + (10 if bits == "4" else 0)
                number = deepcopy(record)
                name = f"{row['model']}-{bits}bit.bin"
                number.update(runtime=runtime, session=f"run-{key}",
                              source=f"https://example.org/runs/{key}",
                              file={"name": name, "bits": bits, "mark": name, "link": ""},
                              command=f"bench --engine {runtime} --file {name}")
                number["values"]["decode_tps"] = {"v": value, "low": value - 1, "high": value + 1}
                data["numbers"][str(key)] = number
    return data


def generate_v2():
    # Four runtimes per row, each with two releases.
    data = generate(750, runtime_count=4)
    data.update(contract=2, title="Finch release tests",
                legend="Green marks the fastest result in each comparison.",
                compares=[{"id": "all", "label": "All runtimes"}], changes=[])
    for a, b in ((1, 2), (2, 3), (3, 4), (1, 4)):
        data["compares"].append({"id": f"engine-{a}~engine-{b}", "label": f"Engines {a} and {b}",
                                 "runtimes": [f"engine-{a}", f"engine-{b}"]})
    data["conditions"][0]["listed"] = True
    data["conditions"].append({"id": "8bit+draft", "label": "8 bit with draft", "listed": False})
    data["rows"][-1]["condition"] = "8bit+draft"
    for i, row in enumerate(data["rows"]):
        draft = row["condition"] == "8bit+draft"
        if draft:
            row["open"] = {"newest": ["The draft configuration was experimental."]}
        for runtime, cell in row["cells"].items():
            key = cell["all"][0]
            number = data["numbers"][str(key)]
            number.update(release="0.2", sources=[number["source"]], known={"bits": "list"},
                          unit="test-01", system="Bench OS", program="bench")
            if draft:
                number["draft"] = {"name": "Finch Mini", "link": "https://example.org/mini", "most": 4}
                number["known"]["draft"] = "name"
            old_key = len(data["numbers"]) + 1
            source = f"https://example.org/runs/{old_key}"
            old = deepcopy(number)
            old.update(day="2026-12-23", release="0.1", source=source, sources=[source],
                       session=f"run-{old_key}")
            data["numbers"][str(old_key)] = old
            cell["all"].append(old_key)
            cell["history"] = [key, old_key]
            if not draft:
                cell["best_in"] = {}
                if runtime == "engine-4":
                    cell["best"] = {v: ["decode_tps"] for v in cell["show"]}
                for compare in data["compares"][1:]:
                    first, second = compare["runtimes"]
                    if runtime in (first, second):
                        cell["best_in"][compare["id"]] = {
                            v: ["decode_tps"] if runtime == second else [] for v in cell["show"]
                        }
            if i < 200 and runtime == "engine-4":
                faster = i % 2 == 0
                factor = 1.1 if faster else 0.9
                old["values"]["decode_tps"] = {"v": number["values"]["decode_tps"]["v"] / factor}
                if not faster:
                    cell["show"]["fastest"]["decode_tps"] = old_key
                data["changes"].append({"row": row["id"], "runtime": runtime, "measure": "decode_tps",
                                        "from": old_key, "to": key, "way": "faster" if faster else "slower",
                                        "percent": 10})
        for attempt in (1, 2):
            data["left_out"].append({
                "what": f"{row['model']} {row['condition']}, attempt {attempt}",
                "why": "The run stopped early.", "source": f"https://example.org/skips/{i}/{attempt}",
                "machine": row["machine"], "processor": row["processor"], "task": row["task"],
                "model": row["model"], "launches": attempt,
            })
    return data


def generate_v3():
    data = generate_v2()
    data["contract"] = 3
    digits = data["measures"][0]["digits"]
    data["measures"].append({"id": "prefill_tps", "label": "Prompt", "unit": "tokens/s", "better": "high", "digits": digits})
    data["measures"].extend({"id": f"phase_{i}_ms", "label": f"Phase {i}", "unit": "ms", "better": "low", "digits": digits}
                            for i in range(1, 109))
    data["together"] = [{"id": "speed", "label": "Decode and prompt speed",
                         "measures": ["decode_tps", "prefill_tps"]}]
    data["tasks"].extend({"id": f"text-{i}k", "label": f"Text, {i}K in, 256 out"} for i in range(2, 31))
    draft = data["conditions"].pop()
    for i in range(2, 69):
        bits = 4 if i % 2 == 0 else 8
        group = (i // 2) * 16
        data["conditions"].append({"id": f"{bits}bit-g{group}", "label": f"{bits} bit, groups of {group}",
                                   "listed": i < 10})
    data["conditions"].append(draft)
    data["differs"] = [{"row": "r1", "runtime": "engine-1", "view": "day", "measure": "decode_tps",
                        "text": "The second count gave 30.8 tokens/s."}]

    # Keep the change rows listed and the draft on the final row.
    # Pair the other conditions to match the alternating 4 and 8 bit files.
    pairs = data["conditions"][:-1] + [data["conditions"][1]]
    folded = {c["id"] for c in data["conditions"] if c.get("listed") is False}
    for i, row in enumerate(data["rows"]):
        row["task"] = data["tasks"][(i // 2) % len(data["tasks"])]["id"]
        if len(data["changes"]) <= i < len(data["rows"]) - 1:
            row["condition"] = pairs[i % len(pairs)]["id"]
        for attempt in range(2):
            data["left_out"][2 * i + attempt].update(
                task=row["task"], what=f"{row['model']} {row['condition']}, attempt {attempt + 1}")
        row["day"] = {"day": row["day"]}
        row["coverage"] = {"day": [4, 4]}
        phase = f"phase_{i % 108 + 1}_ms"
        for j, cell in enumerate(row["cells"].values()):
            key = cell["all"][0]
            for ref in cell["all"]:
                number = data["numbers"][str(ref)]
                number["context"] = 32768
                values = number["values"]
                values["prefill_tps"] = {"v": 300 + i + j, "low": 295 + i + j, "high": None}
                values[phase] = {"v": 20 - j, "low": None, "high": 22 - j}
            for choices in cell["show"].values():
                choices.update({"prefill_tps": key, phase: key})
            cell["why"] = {"*": "Other phases were not timed."}
            if row["condition"] in folded:
                cell.pop("best", None)
                cell.pop("best_in", None)
            else:
                for marks in [cell.get("best", {}), *cell["best_in"].values()]:
                    for winners in marks.values():
                        if winners:
                            winners.extend(["prefill_tps", phase])
    data["left_out"][0]["source"] = "records/skips/1.json"
    data["numbers"]["1"].update(source="records/1.json", command=None, words=["Trial build"])
    data["rows"][0]["cells"]["engine-1"].update(
        why={"newest": {"phase_2_ms": "No timer for phase 2."}, "*": "Other phases were not timed."},
        beside={"newest": [{"measure": "prefill_tps", "text": "estimate"}]})
    return data


if __name__ == "__main__":
    generators = {(): generate, ("2",): generate_v2, ("3",): generate_v3}
    generator = generators.get(tuple(sys.argv[1:]))
    if generator is None:
        sys.exit("Usage: python3 page/samples/11-large.py [2|3]")
    json.dump(generator(), sys.stdout, ensure_ascii=False)
    print()
