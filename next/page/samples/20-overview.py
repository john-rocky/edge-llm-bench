"""Print 20-overview.json. All readings and annotations are synthetic."""

import json


MODELS = [
    ("qwen3-4b", "Qwen3-4B"), ("reed-1b", "Reed 1B"), ("lark-2b", "Lark_2.0B"),
    ("finch-3b", "Finch 3B"), ("moss-5b", "Moss 5B"), ("tern-7b", "Tern 7B"),
    ("dune-8b", "Dune 8B"), ("gale-9b", "Gale 9B"),
]
ENGINES = [
    ("litert-lm", "LiteRT-LM", "v0.21.0"),
    ("llama-cpp", "llama.cpp", "b13368-snapdragon"),
    ("executorch", "ExecuTorch", "0123456789abcdef0123456789abcdef01234567"),
    ("quartz-next", "Quartz Next", "0.3-preview"),
    ("mlx", "MLX", "2.6"),
    ("swift-run", "Swift Run", "1.5"),
]
MEASURES = ("decode_tps", "prefill_tps")


def generate():
    rows, numbers = [], {}
    data = {
        "contract": 3, "title": "On-device speed", "legend": "Green marks the fastest result.",
        "made": {"at": "2026-12-29T08:00:00Z", "source": "Morning runs", "link": "https://example.org/runs"},
        "measures": [{"id": key, "label": label, "unit": "tokens/s", "better": "high",
                      "digits": [[99.95, 0], [9.995, 1], [0, 2]]}
                     for key, label in zip(MEASURES, ("Decode", "Prompt"))],
        "together": [{"id": "speed", "label": "Decode and prompt speed", "measures": list(MEASURES)}],
        "views": [{"id": "newest", "label": "Newest", "about": "Latest run for each runtime."}],
        "machines": [{"id": "pocket", "label": "Pocket P5", "kind": "Phone"},
                     {"id": "studio", "label": "Studio workstation", "kind": "Desktop"},
                     {"id": "kite", "label": "Kite K2", "kind": "Phone"}],
        "processors": [{"id": key, "label": key.upper()} for key in ("gpu", "cpu", "npu")],
        "tasks": [{"id": "text-1k", "label": "Text, 1K in, 256 out"},
                  {"id": "chat", "label": "Chat, 128 in, 64 out"}],
        "models": [{"id": key, "label": label} for key, label in MODELS],
        "conditions": [{"id": "4bit", "label": "4 bit"}, {"id": "8bit", "label": "8 bit"},
                       {"id": "4bit+kernels=x", "label": "4 bit, kernels x", "listed": False},
                       {"id": "4bit+draft", "label": "4 bit, with a draft model", "listed": False}],
        "runtimes": [{"id": key, "label": label} for key, label, _ in ENGINES],
        "rows": rows, "numbers": numbers,
    }

    def line(machine, processor, model, engines, condition=0, task="text-1k"):
        cells = {}
        rows.append({"id": f"r{len(rows) + 1}", "machine": machine, "processor": processor,
                     "task": task, "model": MODELS[model][0],
                     "condition": data["conditions"][condition]["id"], "cells": cells})
        scale = 4 if machine == "studio" else 0.5 if processor == "cpu" else 1
        for index in engines:
            runtime, _, release = ENGINES[index]
            key = len(numbers) + 1
            values = {"decode_tps": {"v": round(scale * (18 + key * 13 % 47 + 0.3), 2)},
                      "prefill_tps": {"v": scale * (160 + key * 73 % 510)}}
            numbers[str(key)] = {"runtime": runtime, "release": release,
                                 "day": f"2026-12-{29 - key * 7 % 20:02d}", "values": values}
            cell = {"all": [key], "show": {"newest": {m: key for m in MEASURES}}}
            if key % 3 == 0:
                note = {"text": "estimate", "measure": "prefill_tps"} if key == 3 else "warm start"
                cell["beside"] = {"newest": [note]}
            cells[runtime] = cell
        if condition < 2:
            for measure in MEASURES:
                winner = max(cells.values(), key=lambda c: numbers[str(c["all"][0])]["values"][measure]["v"])
                winner.setdefault("best", {"newest": []})["newest"].append(measure)
        return cells

    for i in range(7):
        line("pocket", "gpu", i, [0, 1] if i < 5 else [i - 5])
    for i in range(8):
        cells = line("pocket", "cpu", i, range(4 if i < 3 else 2))
        if i == 0:
            cells["swift-run"] = {"all": [], "why": {"*": "No CPU build available."}}
    for i in range(13):
        engines = [j for j, count in enumerate((13, 12, 11, 4, 2, 2)) if i < count]
        line("studio", "gpu", i // 2, engines, i % 2)
    for i in range(2):
        line("kite", "npu", i, [0])

    # Nine additional folded lines in Text, and a separate small task.
    for i in range(9):
        line("pocket" if i < 3 else "studio", "gpu", i % 7, [i % 2], 2 + i % 2)
    for i in range(2):
        line("pocket", "cpu", i, [0, 1], task="chat")
    return data


if __name__ == "__main__":
    print(json.dumps(generate(), ensure_ascii=False, indent=2))
