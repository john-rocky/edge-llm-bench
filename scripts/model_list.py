#!/usr/bin/env python3
"""The one list of the models this bench follows: models/tracked-models.json.

    python3 scripts/model_list.py check              # the list against itself, the weekly tables and what it generates
    python3 scripts/model_list.py counts             # how many models, how many complete same-bits sets
    python3 scripts/model_list.py add ORG/NAME --why pipeline [--name "Display name"]
                                                     # find the files of every runtime, read their bits and the licence
    python3 scripts/model_list.py intake [--since YYYY-MM-DD] [--dry-run]
                                                     # add the text models whose .litertlm was published since then
    python3 scripts/model_list.py licence ORG/NAME --note "what the text allows"     # a person read the whole text
    python3 scripts/model_list.py answer FILE_REF pass|fail --on DEVICE --record PATH
                                                     # what a short question got from one file
    python3 scripts/model_list.py write              # regenerate the tables and the catalog below

Generated from the list, never edited by hand:
    matrices/dashboard-tracked-v1-{mac,ios,android}.cells   the same-bits rows
    models/extra-catalog.json                                the ids those rows use, for the Mac yardstick and the
                                                             iPhone app (BENCH_EXTRA_CATALOG)

A row is written only when its file passed the answer check, the licence text was read, and the device holds the file.
Whatever keeps a model out is a line in the list, not a silence. Speeds are never written here: they live in results/.
Field reference: docs/model-list.md. Stdlib only.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_bits  # noqa: E402
import model_files  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LIST = ROOT / "models" / "tracked-models.json"
CATALOG = ROOT / "models" / "extra-catalog.json"
SCHEDULE = ROOT / "ops" / "dashboard-v1" / "schedule.json"
WEEKLY = ROOT / "matrices" / "dashboard-text-v1.cells"
PLATFORMS = ("mac", "ios", "android")
WHY = {"weekly-v1", "core", "aa-phone", "aa-desktop", "pipeline"}
# the text row first: its answer is read before the rate of the forced-length row is used
TASKS = {"mac": ("long-context-1024-gen256", "native-benchmark-1024x256"),
         "ios": ("long-context-1024-gen256", "native-benchmark-1024x256"),
         "android": ("long-context-1024-gen256",)}
HEAVY_BYTES = 2_000_000_000  # a row of a larger file rests first
STANDARD_LICENCES = {
    "apache-2.0": ("apache license", "version 2.0, january 2004", "grant of patent license"),
    "mit": ("permission is hereby granted, free of charge", "without restriction"),
}
BASE_NAME = re.compile(r"[-_]base([-_]|$)", re.I)
RESTRICTS = ("non-commercial", "noncommercial", "non commercial", "research purposes only", "research use only")


def load() -> dict:
    return json.loads(LIST.read_text())


def save(d: dict) -> None:
    d["models"].sort(key=lambda m: (m["params_b"] or 0, m["id"]))
    LIST.write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n")


def ref_of(f: dict) -> str:
    return f"{f['repo']}/{f['file']}".rstrip("/")


# ---------------------------------------------------------------- adding a model
def read_licence(base: str, today: str) -> dict:
    """The licence of the model's own repo. `read` is set only when the repo's licence file is a standard Apache-2.0 or
    MIT text. A publisher that names one of those two on its own card and ships no file gives `declared`: enough to
    measure files others published, not to make or host one. Anything else waits for a person."""
    info = model_bits.hub_json(f"models/{base}")
    names = [s["rfilename"] for s in info["siblings"]]
    tag = next((t.split(":", 1)[1] for t in info.get("tags", []) if t.startswith("license:")), None)
    file = next((n for n in names if re.fullmatch(r"licen[sc]e(\.(txt|md))?", n, re.I)), None)
    out = {"tag": tag, "file": None, "sha256": None, "read": None, "declared": None}
    if file is None and tag in STANDARD_LICENCES:
        return {**out, "declared": today, "note": f"{tag} on the publisher's own card; no licence file in the repo"}
    if file is None:
        return {**out, "note": "no licence file in the model's repo: a person reads the terms its card names"}
    url = f"{model_bits.HUB}/{base}/resolve/{info['sha']}/{urllib.parse.quote(file)}"
    try:
        with model_bits.open_hub(url) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        return {**out, "file": f"{base}/{file}", "note": f"the licence file did not open (HTTP {e.code})"}
    text = re.sub(r"\s+", " ", raw.decode("utf-8", "replace")).lower()
    out.update(file=f"{base}/{file}", sha256=hashlib.sha256(raw).hexdigest())
    for kind, marks in STANDARD_LICENCES.items():
        limit = 14000 if kind == "apache-2.0" else 2000  # a longer text has terms of its own added
        if all(m in text for m in marks) and not any(w in text for w in RESTRICTS) and len(text) < limit:
            return {**out, "read": today, "note": f"the standard {kind} text"}
    return {**out, "note": "not a standard Apache-2.0 or MIT text: a person reads it first"}


def merge_files(old: list[dict], found: list[dict]) -> list[dict]:
    """The found files; an answer stays with a file only while its content is the same."""
    by_ref = {ref_of(f): f for f in old}
    out = []
    for f in found:
        f = {k: v for k, v in f.items()}
        was = by_ref.pop(ref_of(f), None)
        f["answer"] = was["answer"] if was and was["sha256"] == f["sha256"] else None
        out.append(f)
    return out + [f for f in by_ref.values() if f.get("by_hand")]


def add(d: dict, base: str, why: list[str], name: str | None, today: str) -> dict:
    known = json.loads(model_files.BITS_FILE.read_text()) if model_files.BITS_FILE.exists() else {}
    found = model_files.line_up(base, known, lambda s: print(s, file=sys.stderr, flush=True))
    model_files.BITS_FILE.write_text(json.dumps(dict(sorted(known.items())), indent=1) + "\n")
    entry = next((m for m in d["models"] if m["base"] == base), None)
    if entry is None:
        info = model_bits.hub_json(f"models/{base}")
        params = (info.get("safetensors") or {}).get("total")
        entry = {"id": base.split("/")[1].lower(), "name": name or base.split("/")[1], "base": base,
                 "released": info["createdAt"][:10], "params_b": round(params / 1e9, 2) if params else None,
                 "why": [], "added": today, "licence": read_licence(base, today), "thinking": None, "files": [],
                 "sets": {}, "skip": {}}
        d["models"].append(entry)
    entry["why"] = sorted(set(entry["why"]) | set(why))
    entry["files"] = merge_files(entry["files"], found["files"])
    entry["sets"] = found["sets"]
    entry["unread"] = found["unread"]
    return entry


def published(since: str) -> list[tuple[str, str, str]]:
    """(published, LiteRT repo, base model) of the text models whose .litertlm appeared on the Hub since a day."""
    out = {}
    for author in model_files.LITERT_ORGS:
        fields = "".join(f"&expand[]={x}" for x in ("createdAt", "tags", "siblings", "pipeline_tag"))
        for m in model_bits.hub_json(f"models?author={author}&sort=createdAt&direction=-1&limit=200{fields}"):
            files = [x["rfilename"].lower() for x in m["siblings"]]
            runs = [f for f in files if f.endswith(".litertlm") and not any(w in f for w in model_files.TARGETED)]
            bases = [t.split(":", 1)[1] for t in m["tags"] if re.fullmatch(r"base_model:[^:]+/[^:]+", t)]
            if m["createdAt"][:10] >= since and runs and len(bases) == 1 and m.get("pipeline_tag") == "text-generation":
                out.setdefault(bases[0], (m["createdAt"][:10], m["id"], bases[0]))
    return sorted(out.values())


def intake(d: dict, since: str, today: str, dry_run: bool) -> list[dict]:
    """Every newly published text model that is not in the list yet enters it. A model whose files are found but whose
    set is not complete enters too, with the reason."""
    new = []
    for day, repo, base in published(since):
        if any(m["base"] == base for m in d["models"]):
            continue
        why = d["intake_skip"].get(base) or ("a base checkpoint, no chat to check" if BASE_NAME.search(base) else None)
        if why:
            print(f"{day} {repo} (base {base}): left out: {why}")
        else:
            new.append((day, repo, base))
    for day, repo, base in new:
        print(f"{day} {repo} (base {base})" + (": would be added" if dry_run else ""), flush=True)
    if dry_run:
        return []
    added = []
    for day, repo, base in new:
        m = add(d, base, ["pipeline"], None, today)
        m["litert_published"] = day
        added.append(m)
        save(d)  # a later model that fails does not lose this one
    d["intake_until"] = today
    return added


# ---------------------------------------------------------------- what a set still needs
def members(m: dict, s: str, runtime: str) -> list[dict]:
    return [f for f in m["files"] if f["runtime"] == runtime and f["set"] == s]


def set_state(m: dict, s: str) -> str:
    """complete (a file per runtime at the same bits), or the runtimes without one."""
    gone = [r for r in model_files.RUNTIMES if not members(m, s, r)]
    return "complete" if not gone else "no file: " + ", ".join(gone)


def licence_ok(m: dict) -> bool:
    return bool(m["licence"]["read"] or m["licence"].get("declared"))


def passed(f: dict) -> bool:
    return bool(f.get("answer")) and f["answer"]["result"] == "pass"


def pick(m: dict, s: str, runtime: str, backend: str = "gpu") -> dict | None:
    """The file a row runs: one that passed the answer check; for a LiteRT-LM GPU row the newest GPU build first."""
    files = [f for f in members(m, s, runtime) if passed(f)]
    if runtime == "litert-lm" and backend == "gpu":
        files.sort(key=lambda f: (re.findall(r"gpu.*?v(\d+)", f["file"]) or [""])[-1], reverse=True)
    elif runtime == "litert-lm":
        files.sort(key=lambda f: "gpu" in f["file"].lower())
    return files[0] if files else None


def holds(d: dict, m: dict, device: str, files: list[dict]) -> str | None:
    """None when the device holds every file, else the reason."""
    if device in m["skip"]:
        return m["skip"][device]
    limit = d["devices"][device]["max_file_bytes"]
    big = max(f["bytes"] for f in files)
    if big > limit:
        return f"the largest file is {big / 1e9:.1f} GB, over this device's {limit / 1e9:.1f} GB"
    return None


# ---------------------------------------------------------------- what is generated
def compiled_ids() -> dict[tuple[str, str], str]:
    """{(Hub repo, file): id} of the app's compiled catalog; a tracked file that is in it keeps that id."""
    text = (ROOT / "ios/BenchmarkApp/Sources/Models/ModelCatalog.swift").read_text()
    out = {}
    for block in re.split(r"\bModelInfo\(\n", text)[1:]:
        field = {k: v for k, v in re.findall(r'^\s+(id|hfRepoId|primaryFile): "([^"]*)"', block.split("\n        )")[0], re.M)}
        if "id" in field and "hfRepoId" in field:
            out.setdefault((field["hfRepoId"], field.get("primaryFile", "")), field["id"])
    return out


def catalog_id(f: dict, compiled: dict) -> str:
    own = f["repo"] if f["runtime"] == "mlx-swift" else f"{f['repo']}/{Path(f['file']).stem}"
    return compiled.get((f["repo"], f["file"]), own)


def gpu_build() -> str:
    """The Android GPU build the weekly table names, so both tables move together."""
    builds = set(re.findall(r"^android .* engine-build=(\S+)", WEEKLY.read_text(), re.M))
    if len(builds) != 1:
        raise ValueError(f"{WEEKLY.name} names {len(builds)} Android GPU builds: {sorted(builds)}")
    return builds.pop()


def platform_rows(d: dict, platform: str) -> tuple[list[str], list[dict]]:
    """(the lines of one platform's table, the files they run)."""
    devices = [k for k, v in d["devices"].items() if v["platform"] == platform]
    compiled = compiled_ids()
    runtimes = [r for r in model_files.RUNTIMES if platform != "android" or r != "mlx-swift"]
    lines, used = [], []
    for m in d["models"]:
        for s in model_files.SETS:
            if set_state(m, s) != "complete":
                continue
            if m.get("rows_in"):
                lines += ["", f"# --- {m['name']} {s}: its rows are in {m['rows_in']}"]
                continue
            arms = []  # (runtime, file, options)
            for r in runtimes:
                for backend in (("cpu", "gpu") if platform == "android" and r == "litert-lm" else ("gpu",)):
                    opts = []
                    if platform == "android" and r == "litert-lm":
                        opts.append(f"backend={backend}")
                        if backend == "gpu":
                            opts.append(f"engine-build={gpu_build()}")
                    arms.append((r, pick(m, s, r, backend), opts))
            if any(f is None for _, f, _ in arms):
                unchecked = sorted({r for r, f, _ in arms if f is None})
                lines += ["", f"# --- {m['name']} {s}: no rows, no file that passed the answer check: {', '.join(unchecked)}"]
                continue
            if not licence_ok(m):
                lines += ["", f"# --- {m['name']} {s}: no rows, the licence is not read yet"]
                continue
            files = [f for _, f, _ in arms]
            out = {dev: why for dev in devices if (why := holds(d, m, dev, files))}
            if len(out) == len(devices):
                lines += ["", f"# --- {m['name']} {s}: no rows, " + "; ".join(f"{k}: {v}" for k, v in out.items())]
                continue
            lines += ["", f"# --- {m['name']} {s} ---"]
            for task in TASKS[platform]:
                for r, f, opts in arms:
                    o = list(opts)
                    if f["bytes"] > HEAVY_BYTES:
                        o.append("cooldown=60" if platform == "mac" else "cooldown=300")
                    if platform == "android":
                        o.append(f"file={f['file']}")
                    if platform != "android":
                        o.insert(0, "runs=4")
                    o.append("context-tokens=2048")
                    if out:
                        o.append(f"exclude-on={','.join(sorted(out))}:file-over-this-device-limit-models-tracked-models-json")
                    model = f["repo"] if platform == "android" else catalog_id(f, compiled)
                    lines.append(" ".join([platform, r, model, task, *o]))
                    used.append(f)
    return lines, used


def table(d: dict, platform: str) -> str:
    lines, _ = platform_rows(d, platform)
    head = [f"# Same-bits rows, {platform}. GENERATED by scripts/model_list.py write from models/tracked-models.json:",
            "# edit the list, not this file. In a set every runtime's file stores every weight group at the same width",
            "# (w4 = 4 bits, w8 = 8 bits), read from the file itself (models/file-bits.json; docs/model-list.md).",
            "# 1,024 tokens in, 256 out, context 2,048. Accuracy on one common yardstick is not part of this table:",
            "# a speed gap may also come from the files (methodology/fairness-rules.md, section 3)."]
    anchor = {"mac": "mac mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1 runs=3",
              "ios": "ios mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1 runs=3",
              "android": "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf"}
    return "\n".join([*head, "", anchor[platform], *lines]) + "\n"


def catalog(d: dict) -> str:
    out: dict = {"_doc": "GENERATED by scripts/model_list.py write from models/tracked-models.json. The Mac yardstick "
                         "and the iPhone app read it as BENCH_EXTRA_CATALOG, so a model added to the list runs without "
                         "a change to ModelCatalog.swift."}
    compiled = compiled_ids()
    names = {m["base"]: m for m in d["models"]}
    seen = set()
    for platform in ("mac", "ios"):
        for f in platform_rows(d, platform)[1]:
            i = catalog_id(f, compiled)
            if i in seen or i in compiled.values():
                continue
            seen.add(i)
            m = next(x for x in names.values() if any(ref_of(y) == ref_of(f) for y in x["files"]))
            e = {"id": i, "displayName": f"{m['name']} ({f['set']})", "quantization": quant_label(f),
                 "hfRepoId": f["repo"], "hfFilePatterns": [f["file"]] if f["file"] else ["*"],
                 "primaryFile": f["file"], "onDiskSizeMB": round(f["bytes"] / 1e6)}
            if m["params_b"]:
                e["parameterCountB"] = m["params_b"]
            if f["runtime"] == "llama.cpp" and m["thinking"] is not None:
                e["chatTemplateThinking"] = m["thinking"]
            out.setdefault(f["runtime"], []).append(e)
    return json.dumps(out, indent=1, ensure_ascii=False) + "\n"


def quant_label(f: dict) -> str:
    g = json.loads(model_files.BITS_FILE.read_text())[f["sha256"]]["groups"]
    return "; ".join(f"{name} {', '.join(x for x, share in v['forms'].items() if share >= 0.001)}" for name, v in g.items())


def generated(d: dict) -> dict[Path, str]:
    out = {ROOT / "matrices" / f"dashboard-tracked-v1-{p}.cells": table(d, p) for p in PLATFORMS}
    out[CATALOG] = catalog(d)
    return out


# ---------------------------------------------------------------- checks
def weekly_tables() -> list[Path]:
    """Every cells file ops/dashboard-v1/schedule.json names."""
    found = set()

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if not k.startswith("_"):
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, str) and x.endswith(".cells"):
            found.add(ROOT / x)

    walk(json.loads(SCHEDULE.read_text()))
    return sorted(found)


def covers(m: dict, model_id: str) -> bool:
    """True when a weekly row's model id is this model's: a tracked file's repo, or a name the list gives it."""
    return any(model_id == f["repo"] or model_id.startswith(f["repo"] + "/") for f in m["files"]) \
        or any(model_id == i or model_id.startswith(i + "/") for i in m.get("weekly_ids", []))


def check(d: dict) -> list[str]:
    errors = []
    known = json.loads(model_files.BITS_FILE.read_text())
    ids = [m["id"] for m in d["models"]]
    errors += [f"{i}: listed twice" for i in sorted({i for i in ids if ids.count(i) > 1})]
    keys = set(json.loads(SCHEDULE.read_text())["devices"])
    errors += [f"device {k}: not in the schedule" for k in d["devices"] if k not in keys]
    for m in d["models"]:
        where = m["id"]
        if not m["why"] or set(m["why"]) - WHY:
            errors.append(f"{where}: why is {m['why']}, want some of {sorted(WHY)}")
        for k in ("name", "base", "released", "added", "licence"):
            if not m.get(k):
                errors.append(f"{where}: no {k}")
        errors += [f"{where}: skip names the device {k}, not in the list" for k in m["skip"] if k not in d["devices"]]
        errors += [f"{where}: skip {k} has no reason" for k, v in m["skip"].items() if not v]
        for f in m["files"]:
            r = ref_of(f)
            if f["sha256"] not in known:
                errors.append(f"{where}: {r}: its bits were never read (models/file-bits.json)")
            elif f["set"] != model_files.set_of(known[f["sha256"]]):
                errors.append(f"{where}: {r}: listed in set {f['set']}, its bits say {model_files.set_of(known[f['sha256']])}")
            a = f.get("answer")
            if a and (a.get("result") not in ("pass", "fail") or not all(a.get(k) for k in ("on", "date", "record"))):
                errors.append(f"{where}: {r}: an answer needs result pass or fail, on, date and record")
        for s in model_files.SETS:
            for r in model_files.RUNTIMES:
                slot = (m["sets"].get(s) or {}).get(r)
                have = [ref_of(f) for f in members(m, s, r)]
                if have and (not isinstance(slot, list) or set(slot) - set(have)):
                    errors.append(f"{where}: set {s} {r} does not name the files that are in it")
                if not have and not (isinstance(slot, dict) and slot.get("missing")):
                    errors.append(f"{where}: set {s} {r}: no file and no reason")
    for path in weekly_tables():
        for n, line in enumerate(path.read_text().splitlines(), 1):
            parts = line.split()
            if len(parts) > 3 and not line.startswith("#") and not any(covers(m, parts[2]) for m in d["models"]):
                errors.append(f"{path.name}:{n}: {parts[2]} is measured weekly and is in no model of the list")
    for path, text in generated(d).items():
        if not path.exists() or path.read_text() != text:
            errors.append(f"{path.relative_to(ROOT)}: not what the list generates: run scripts/model_list.py write")
    return errors


def counts(d: dict) -> dict:
    full = {s: [m["id"] for m in d["models"] if set_state(m, s) == "complete"] for s in model_files.SETS}
    checked = {s: [i for i in full[s] for m in d["models"] if m["id"] == i
                   and all(pick(m, s, r) for r in model_files.RUNTIMES)] for s in model_files.SETS}
    return {"models": len(d["models"]), "with_a_complete_set": len(set(full["w4"]) | set(full["w8"])),
            "complete": full, "complete_and_answers_passed": checked,
            "licence_not_read": [m["id"] for m in d["models"] if not licence_ok(m)],
            "no_complete_set": {m["id"]: {s: set_state(m, s) for s in model_files.SETS} for m in d["models"]
                                if not any(m["id"] in full[s] for s in full)}}


def say(m: dict) -> None:
    print(f"{m['id']}: " + "; ".join(f"{s} {set_state(m, s)}" for s in model_files.SETS)
          + f"; licence {'ok' if licence_ok(m) else 'NOT READ'}: {m['licence']['note']}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("check", "counts", "write"):
        sub.add_parser(c)
    p = sub.add_parser("add")
    p.add_argument("base")
    p.add_argument("--why", action="append", required=True, choices=sorted(WHY))
    p.add_argument("--name")
    p = sub.add_parser("answer")
    p.add_argument("ref")
    p.add_argument("result", choices=("pass", "fail"))
    p.add_argument("--on", required=True)
    p.add_argument("--record", required=True, help="where the question, the text and the verdict are stored")
    p = sub.add_parser("intake")
    p.add_argument("--since", help="default: the day of the last intake, kept in the list")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("licence")
    p.add_argument("base")
    p.add_argument("--note", required=True, help="what the text allows, after reading all of it")
    a = ap.parse_args()
    d, today = load(), datetime.date.today().isoformat()
    if a.cmd == "check":
        errors = check(d)
        print("\n".join(errors) or f"OK: {len(d['models'])} models")
        return bool(errors)
    if a.cmd == "counts":
        print(json.dumps(counts(d), indent=1))
        return 0
    if a.cmd == "add":
        m = add(d, a.base, a.why, a.name, today)
        say(m)
    if a.cmd == "intake":
        for m in intake(d, a.since or d["intake_until"], today, a.dry_run):
            say(m)
        if a.dry_run:
            return 0
    if a.cmd == "licence":
        m = next((m for m in d["models"] if m["base"] == a.base), None)
        if m is None:
            print(f"{a.base} is not in the list", file=sys.stderr)
            return 2
        m["licence"].update(read=today, note=a.note)
    if a.cmd == "answer":
        hit = [f for m in d["models"] for f in m["files"] if ref_of(f) == a.ref]
        if len(hit) != 1:
            print(f"{a.ref}: {len(hit)} files of that name in the list", file=sys.stderr)
            return 2
        hit[0]["answer"] = {"result": a.result, "on": a.on, "date": today, "record": a.record}
    save(d)
    for path, text in generated(d).items():
        path.write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
