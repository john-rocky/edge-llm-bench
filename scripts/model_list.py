#!/usr/bin/env python3
"""The one list of the models this bench follows: models/tracked-models.json.

    python3 scripts/model_list.py check              # the list against itself, the weekly tables and what it generates
    python3 scripts/model_list.py counts             # how many models, how many complete same-bits sets
    python3 scripts/model_list.py add ORG/NAME --why pipeline [--name "Display name"]
                                                     # find the files of every runtime, read their bits and the licence
    python3 scripts/model_list.py intake [--dry-run]   # add the text models whose .litertlm is new on the Hub
    python3 scripts/model_list.py licence ORG/NAME --note "what the text allows"     # a person read the whole text
    python3 scripts/model_list.py answer RECORD.json [...]   # take the verdict of scripts/answer_check.py records
    python3 scripts/model_list.py write              # regenerate the tables and the catalog below

Generated from the list, never edited by hand:
    matrices/dashboard-tracked-v1-{mac,ios,android}.cells            same-bits rows of the weekly round
    matrices/dashboard-tracked-onchange-v1-{mac,ios,android}.cells   same-bits rows run when a model enters the list
                                                             and when a runtime's version changes
    models/extra-catalog.json                                the ids those rows use, for the Mac yardstick and the
                                                             iPhone app (BENCH_EXTRA_CATALOG)

A row is written only when every file it compares passed the answer check, the licence text was read, and the device
holds the files. The list is validated before anything is written from it. The one session anchor of a table is a drift
reference with no claim about bits; it is the weekly tables' own and needs none of this.
Whatever keeps a model out is a line in the list, not a silence. Speeds are never written here: they live in results/.
Field reference: docs/model-list.md. Stdlib only.
"""
from __future__ import annotations

import argparse
import datetime
import functools
import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answer_check  # noqa: E402
import model_bits  # noqa: E402
import model_files  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LIST = ROOT / "models" / "tracked-models.json"
PUBLISHED = ROOT / "models" / "litert-published.json"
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
# sha256 of the normalized terms: Apache-2.0 from "terms and conditions for use" to "end of terms and conditions";
# MIT from "permission is hereby granted" to the end
APACHE_APPENDIX = "97aac86c586234618bc10d5c8a47c91e1189e12bfa685541442978322621b8fb"  # its placeholder copyright line as published
LICENCE_FILE = re.compile(r"(licen[sc]e|copying|terms|policy|eula)[^/]*$", re.I)
STANDARD_LICENCES = {
    "apache-2.0": "9d6ffee88fef15058256aa822373d159664de97cc7f3b5de14dfde903d7278f3",
    "mit": "0cf21bdfd1964a97a8615e128534845826afbc887edc95aa5c925cbf64386b5c",
}
BASE_NAME = re.compile(r"[-_]base([-_]|$)", re.I)


def load() -> dict:
    return json.loads(LIST.read_text())


def save(d: dict) -> None:
    d["models"].sort(key=lambda m: (m["params_b"] or 0, m["id"]))
    model_files.write_text(LIST, json.dumps(d, indent=1, ensure_ascii=False) + "\n")


def ref_of(f: dict) -> str:
    return f"{f['repo']}/{f['file']}".rstrip("/")


# ---------------------------------------------------------------- adding a model
def standard_licence(raw: bytes) -> str | None:
    """apache-2.0 or mit when the text is exactly that licence, nothing added or cut; else None. Lines before the terms
    may only be the title, a version, a URL or a copyright line."""
    text = raw.decode("utf-8", "replace")
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    owner = re.compile(r"(copyright|\(c\)|©)( (\(c\)|©))* \d{4}([-–, ]+\d{4})*,? "
                       r"[A-Za-z0-9&'][A-Za-z0-9&' ]{0,60}(,? (inc|ltd|co|corp|llc|gmbh|ag|sa|bv)\.?)?"
                       r"( and (its |the )?(affiliates|contributors|authors))?\.?", re.I)
    if any(not x.isascii() and not owner.match(x) for x in lines):
        return None  # words the comparison below would not see
    if any(owner.match(x) and re.search(r"commercial|\b(only|use|no|not)\b|restrict|limited to|prohibit|redistribut", x, re.I) for x in lines):
        return None  # a term inside a copyright line
    title = re.compile(r"(the )?mit license( \(mit\))?|apache license|version 2\.0, january 2004|https?://\S+|"
                       r"all rights reserved\.?", re.I)

    def plain(head: str) -> bool:
        return all(title.fullmatch(x.strip()) or owner.fullmatch(x.strip()) for x in head.splitlines() if x.strip())

    def words(x: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", x.lower()).strip()

    m = re.search(r"terms and conditions for use, reproduction, and distribution(.*?)end of terms and conditions(.*)", text,
                  re.I | re.S)
    if m:
        # the appendix's copyright line may be filled in with a year and a name, and with nothing else
        filled = "\n".join("Copyright [yyyy] [name of copyright owner]" if owner.fullmatch(x.strip()) else x
                           for x in m[2].splitlines())
        after = words(filled.replace("https://", "http://"))
        same = hashlib.sha256(words(m[1]).encode()).hexdigest() == STANDARD_LICENCES["apache-2.0"]
        tail = not after or hashlib.sha256(after.encode()).hexdigest() == APACHE_APPENDIX
        return "apache-2.0" if same and tail and plain(text[:m.start()]) else None
    m = re.search(r"permission is hereby granted", text, re.I)
    if m:
        same = hashlib.sha256(words(text[m.start():]).encode()).hexdigest() == STANDARD_LICENCES["mit"]
        return "mit" if same and plain(text[:m.start()]) else None
    return None


def read_licence(base: str, today: str) -> dict:
    """The licence of the model's own repo. `read` is set only when the repo's licence file is a standard Apache-2.0 or
    MIT text. A publisher that names one of those two on its own card and ships no file gives `declared`: enough to
    measure files others published, not to make or host one. Anything else waits for a person."""
    info = model_bits.hub_json(f"models/{base}")
    names = [s["rfilename"] for s in info["siblings"]]
    tag = next((t.split(":", 1)[1] for t in info.get("tags", []) if t.startswith("license:")), None)
    texts = sorted((n for n in names if LICENCE_FILE.search(n)), key=lambda n: (n.upper() != "LICENSE", n))
    file = texts[0] if texts else None
    out = {"tag": tag, "file": None, "sha256": None, "texts": {}, "read": None, "declared": None}
    if file is None and tag in STANDARD_LICENCES:
        return {**out, "declared": today, "note": f"{tag} on the publisher's own card; no licence file in the repo"}
    if file is None:
        return {**out, "note": "no licence file in the model's repo: a person reads the terms its card names"}
    out.update(file=f"{base}/{file}", texts=dict.fromkeys(texts))  # a text that does not open stays null
    raws = {}
    for n in texts:
        try:
            with model_bits.open_hub(f"{model_bits.HUB}/{base}/resolve/{info['sha']}/{urllib.parse.quote(n)}") as r:
                raws[n] = r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (401, 403, 404):
                raise
            out["note"] = f"{n} did not open (HTTP {e.code})"
    out["texts"].update({n: hashlib.sha256(x).hexdigest() for n, x in raws.items()})
    out["sha256"] = out["texts"][file]
    if "note" in out:
        return out
    raw = raws[file]
    kind = standard_licence(raw)
    if kind and len(texts) == 1:
        return {**out, "read": today, "note": f"the standard {kind} text"}
    return {**out, "note": "not a standard Apache-2.0 or MIT text: a person reads it first"}


def stored_answers(f: dict) -> dict:
    """{backend: answer} from the records in results/answer-check that name this file and this content; the newest
    record of a backend counts."""
    out = {}
    for path in sorted(ROOT.glob("results/answer-check/*/*.json")):
        r = json.loads(path.read_text())
        if r.get("ref") == ref_of(f) and r.get("sha256") == f["sha256"] and r.get("runtime") == f["runtime"]:
            out[r["backend"]] = {"result": answer_check.verdict(r), "on": r["on"], "date": r["date"],
                                 "record": str(path.relative_to(ROOT))}
    return out


def merge_files(old: list[dict], found: list[dict]) -> list[dict]:
    """The found files, each with the answers its stored records give for its name and content."""
    by_ref = {ref_of(f): f for f in old}
    out = []
    for f in found:
        f = {k: v for k, v in f.items()}
        by_ref.pop(ref_of(f), None)
        f["answers"] = stored_answers(f)
        out.append(f)
    return out + [f for f in by_ref.values() if f.get("by_hand")]


def add(d: dict, base: str, why: list[str], name: str | None, today: str, litert_repos=()) -> dict:
    known = json.loads(model_files.BITS_FILE.read_text()) if model_files.BITS_FILE.exists() else {}
    base = model_bits.hub_json(f"models/{base}")["id"]  # the Hub's own spelling, also after a rename
    entry = next((m for m in d["models"] if m["base"].lower() == base.lower()), None)
    litert = sorted({*(entry or {}).get("litert_repos", []), *litert_repos})
    found = model_files.line_up(base, known, lambda s: print(s, file=sys.stderr, flush=True), litert)
    model_files.write_text(model_files.BITS_FILE, json.dumps(dict(sorted(known.items())), indent=1) + "\n")
    if entry is None:
        info = model_bits.hub_json(f"models/{base}")
        params = (info.get("safetensors") or {}).get("total")
        taken = {m["id"] for m in d["models"]}
        own = base.split("/")[1].lower()
        entry = {"id": own if own not in taken else base.lower().replace("/", "--"), "name": name or base.split("/")[1], "base": base,
                 "released": info["createdAt"][:10], "params_b": round(params / 1e9, 2) if params else None,
                 "why": [], "added": today, "licence": read_licence(base, today), "thinking": None, "files": [],
                 "sets": {}, "skip": {}, "weekly_round": False}
        d["models"].append(entry)
    else:
        now = read_licence(base, today)
        if any(now[k] != entry["licence"].get(k) for k in ("texts", "file", "tag")):
            entry["licence"] = now  # another text: what was read before does not cover it
    entry["why"] = sorted(set(entry["why"]) | set(why))
    entry["files"] = merge_files(entry["files"], found["files"])
    entry["sets"] = found["sets"]
    entry["unread"] = found["unread"]
    if litert:
        entry["litert_repos"] = litert
    return entry


# models/litert-published.json: {repo: {"commit": sha or null, "files": {path: {"oid": content, "state": why done}}}}.
# A file is in it only when nothing is left to do for that content at that path: "tracked" (its content is in the list),
# "unreadable: ..." (its form cannot be read) or "left out: ..." (on purpose). One rule: a path whose content on the Hub
# differs from the content kept here is read again. Nothing else decides.
def settled(d: dict, kept: dict) -> dict:
    """`kept` without the "tracked" files whose content the list no longer has: they are read again."""
    shas = {f["sha256"] for m in d["models"] for f in m["files"]}
    out = {}
    for repo, r in kept.items():
        files = {p: e for p, e in r["files"].items() if e["state"] != "tracked" or e["oid"] in shas}
        out[repo] = {"commit": r["commit"] if files == r["files"] else None, "files": files}
    return out


def published(kept: dict) -> tuple[dict, dict]:
    """(the ledger's entries still true on the Hub, {base: {ref: content}} of every path whose content is not the
    kept one; base "" when the card names none or several)."""
    now, new = {}, {}
    for author in model_files.LITERT_ORGS:
        fields = "".join(f"&expand[]={x}" for x in ("sha", "tags", "siblings", "pipeline_tag"))
        for m in model_bits.hub_pages(f"models?author={author}&limit=1000{fields}"):
            runs = {x["rfilename"] for x in m["siblings"] if x["rfilename"].endswith(".litertlm")
                    and not model_files.TARGETED.search(x["rfilename"])}
            if not runs or m.get("pipeline_tag") != "text-generation":
                continue
            old = kept.get(m["id"], {"commit": None, "files": {}})
            if old["commit"] == m["sha"]:
                now[m["id"]] = old
                continue
            tree = model_bits.hub_pages(f"models/{m['id']}/tree/{m['sha']}?recursive=true")
            hub = {x["path"]: (x.get("lfs") or {}).get("oid") for x in tree if x["path"] in runs}
            if set(hub) != runs or not all(hub.values()):
                raise ValueError(f"{m['id']}: its listing and its tree differ: run the intake again")
            same = {p: e for p, e in old["files"].items() if hub.get(p) == e["oid"]}
            now[m["id"]] = {"commit": m["sha"], "files": same, "hub": hub}
            fresh = {f"{m['id']}/{p}": o for p, o in hub.items() if p not in same}
            bases = [t.split(":", 1)[1] for t in m["tags"] if re.fullmatch(r"base_model:[^:]+/[^:]+", t)]
            base = bases[0] if len(bases) == 1 else ""
            if fresh:
                new.setdefault(base.lower(), (base, {}))[1].update(fresh)
    return now, {base: files for base, files in new.values()}


def intake(d: dict, today: str, dry_run: bool) -> tuple[list[dict], bool]:
    """(the models read, whether nothing is left to do). Every text model with a .litertlm path whose content is new
    enters the list, or is read again when it is in it; a model whose set is not complete enters too, with the reason.
    A tracked file whose content changed on the Hub loses its answers at once, so no row names it."""
    now, new = published(settled(d, json.loads(PUBLISHED.read_text())))
    hub = {repo: r.pop("hub") for repo, r in now.items() if "hub" in r}  # the repos whose tree was read now
    for x in d["models"]:
        moved = [f for f in x["files"] if f.get("runtime") == "litert-lm" and f["repo"] in hub
                 and hub[f["repo"]].get(f["file"]) != f["sha256"]]
        for f in moved:
            f["answers"] = {}  # changed or gone: no row names it from now on
        if moved:
            refs = {f"{r}/{p}": o for r in sorted({f["repo"] for f in x["files"] if f["runtime"] == "litert-lm"} & set(hub))
                    for p, o in hub[r].items()}
            new.setdefault(x["base"].lower(), {}).update(refs)
            print(f"{x['base']}: {', '.join(ref_of(f) for f in moved)}: changed or gone on the Hub, read again", flush=True)
    new = {b: files for b, files in new.items()}
    skip = {k.lower(): v for k, v in d["intake_skip"].items()}
    fresh = {r: o for files in new.values() for r, o in files.items()}
    added, done = [], {}  # done: {ref: {"oid", "state"}}
    if not dry_run:
        for f in (f for m in d["models"] for f in m["files"]):
            if fresh.get(ref_of(f), f["sha256"]) != f["sha256"]:
                f["answers"] = {}
    spelled = {x["base"].lower(): x["base"] for x in d["models"] if x.get("base")}
    new = {spelled.get(b.lower(), b): f for b, f in new.items()}
    merged: dict = {}
    for b, f in new.items():
        merged.setdefault(b.lower(), (b, {}))[1].update(f)
    new = dict(merged.values())
    for base, files in sorted(new.items()):
        why = "its card does not name one base model" if not base else skip.get(base.lower()) \
            or ("a base checkpoint, no chat to check" if BASE_NAME.search(base) else None)
        print(f"{base or 'no base'}: {', '.join(files)}: "
              + (f"left out: {why}" if why else "would be read" if dry_run else "new"), flush=True)
        if dry_run or not base:
            continue  # a card can be corrected without touching the file: tried again
        if why:
            done.update({r: {"oid": o, "state": f"left out: {why}"} for r, o in files.items()})
            continue
        before = json.dumps(d)
        m = add(d, base, ["pipeline"], None, today, sorted({"/".join(r.split("/")[:2]) for r in files}))
        errors = validate(d)
        if errors:
            d.clear()
            d.update(json.loads(before))
            print(f"{base}: NOT READ, the next intake tries again: " + "; ".join(errors[:5]), file=sys.stderr)
            continue
        shas = {f["sha256"] for f in m["files"]}
        lasting = {u["ref"]: u["error"] for u in m["unread"] if u.get("error", "").startswith("ValueError")}
        for r, o in files.items():
            if o in shas:
                done[r] = {"oid": o, "state": "tracked"}
            elif r in lasting:
                done[r] = {"oid": o, "state": "unreadable: " + lasting[r][:120]}
        added.append(m)
        save(d)  # a later model that fails does not lose this one; the tables follow at the end
    left = set(fresh) - set(done)
    if not dry_run:
        for r, e in done.items():
            repo, path = "/".join(r.split("/")[:2]), "/".join(r.split("/")[2:])
            now[repo]["files"][path] = e
        for repo in now:
            if any(r.startswith(repo + "/") for r in left):
                now[repo]["commit"] = None  # its tree is read again
        model_files.write_text(PUBLISHED, json.dumps(dict(sorted(now.items())), indent=1) + "\n")
    return added, not left


# ---------------------------------------------------------------- what a set still needs
def members(m: dict, s: str, runtime: str) -> list[dict]:
    return [f for f in m["files"] if f["runtime"] == runtime and f["set"] == s]


def set_state(m: dict, s: str) -> str:
    """complete (a file per runtime at the same bits), or the runtimes without one."""
    gone = [r for r in model_files.RUNTIMES if not members(m, s, r)]
    return "complete" if not gone else "no file: " + ", ".join(gone)


def licence_ok(m: dict) -> bool:
    lic = m["licence"]
    return bool(lic["read"] or (lic.get("declared") and lic["tag"] in STANDARD_LICENCES and not lic["file"]))


def passed(f: dict) -> bool:
    """At least one pass, and no fail on any backend."""
    got = [a["result"] for a in (f.get("answers") or {}).values()]
    return bool(got) and set(got) == {"pass"}


def pick(m: dict, s: str, runtime: str, backend: str = "gpu") -> dict | None:
    """The file a row runs: one that passed the answer check; for a LiteRT-LM GPU row the newest GPU build first."""
    failed = {f["sha256"] for f in m["files"] if any(a["result"] == "fail" for a in f["answers"].values())}
    files = [f for f in members(m, s, runtime) if passed(f) and f["sha256"] not in failed]  # also under another name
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
@functools.lru_cache(None)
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
    """The compiled id of exactly this file, else a new one: never an id that already means another file."""
    if (f["repo"], f["file"]) in compiled:
        return compiled[f["repo"], f["file"]]
    own = f["repo"] if f["runtime"] == "mlx-swift" else f"{f['repo']}/{Path(f['file']).stem}"
    return own if own not in compiled.values() and "/" not in f["file"] else ref_of(f)


def gpu_build() -> str:
    """The Android GPU build the weekly table names, so both tables move together."""
    builds = set(re.findall(r"^android .* engine-build=(\S+)", WEEKLY.read_text(), re.M))
    if len(builds) != 1:
        raise ValueError(f"{WEEKLY.name} names {len(builds)} Android GPU builds: {sorted(builds)}")
    return builds.pop()


def platform_rows(d: dict, platform: str, weekly: bool | None = None) -> tuple[list[str], list[dict]]:
    """(the lines of one platform's table, the files they run). `weekly`: only the models in, or not in, the weekly
    round; None takes both. A retired model has no rows; its results stay in results/."""
    devices = [k for k, v in d["devices"].items() if v["platform"] == platform]
    compiled = compiled_ids()
    runtimes = [r for r in model_files.RUNTIMES if platform != "android" or r != "mlx-swift"]
    lines, used = [], []
    for m in d["models"]:
        if m.get("retired") or (weekly is not None and m["weekly_round"] != weekly):
            continue
        states = {s: set_state(m, s) for s in model_files.SETS}
        if "complete" not in states.values():
            lines += ["", f"# --- {m['name']}: no complete set. " + "; ".join(f"{s} {v}" for s, v in states.items())]
        for s in model_files.SETS:
            if states[s] != "complete":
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
            unchecked = [r for r in model_files.RUNTIMES if pick(m, s, r) is None]
            if unchecked:
                lines += ["", f"# --- {m['name']} {s}: no rows, no file that passed the answer check: {', '.join(unchecked)}"]
                continue
            if not licence_ok(m):
                lines += ["", f"# --- {m['name']} {s}: no rows, the licence is not read yet"]
                continue
            files = [f for _, f, _ in arms]
            out = {dev: why for dev in devices if (why := holds(d, m, dev, files))}
            if len(out) == len(devices) or (out and platform != "android"):  # only Android rows take exclude-on
                lines += ["", f"# --- {m['name']} {s}: no rows, " + "; ".join(f"{k}: {v}" for k, v in out.items())]
                continue
            lines += ["", f"# --- {m['name']} {s} ---"]
            lines += [f"#   {ref_of(f)} revision {f['revision'][:12]} content {f['sha256'][:12]}"
                      for f in {ref_of(f): f for f in files}.values()]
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


def table(d: dict, platform: str, weekly: bool) -> str:
    lines, _ = platform_rows(d, platform, weekly)
    when = "the weekly round" if weekly else "run when a model enters the list and when a runtime's version changes"
    head = [f"# Same-bits rows, {platform}: {when}.",
            "# GENERATED by scripts/model_list.py write from models/tracked-models.json:",
            "# edit the list, not this file. In a set every runtime's file stores each weight group at the same width",
            "# (w4, w8, w4e8, w4h8: docs/model-list.md), read from the file itself (models/file-bits.json).",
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
                 "hfRepoId": f["repo"], "hfFilePatterns": shards(f) if f["file"] else ["*"],
                 "primaryFile": f["file"], "onDiskSizeMB": round(f["bytes"] / 1e6)}
            if m["params_b"]:
                e["parameterCountB"] = m["params_b"]
            if f["runtime"] == "llama.cpp" and m["thinking"] is not None:
                e["chatTemplateThinking"] = m["thinking"]
            out.setdefault(f["runtime"], []).append(e)
    return json.dumps(out, indent=1, ensure_ascii=False) + "\n"


def shards(f: dict) -> list[str]:
    return [re.sub(r"-00001-of-", f"-{i:05d}-of-", f["file"]) for i in range(1, f["shards"] + 1)]


def quant_label(f: dict) -> str:
    g = json.loads(model_files.BITS_FILE.read_text())[f["sha256"]]["groups"]
    return "; ".join(f"{name} {', '.join(x for x, share in v['forms'].items() if share >= 0.001)}" for name, v in g.items())


def generated(d: dict) -> dict[Path, str]:
    out = {ROOT / "matrices" / f"dashboard-tracked-{name}v1-{p}.cells": table(d, p, weekly)
           for p in PLATFORMS for name, weekly in (("", True), ("onchange-", False))}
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


def record_errors(f: dict, backend: str) -> list[str]:
    """What is wrong with a file's answer: the stored record must name this file and content, and show the verdict."""
    a = f["answers"][backend]
    path = ROOT / a["record"]
    if not path.is_file():
        return [f"no answer record {a['record']}"]
    r = json.loads(path.read_text())
    want = {"ref": ref_of(f), "runtime": f["runtime"], "sha256": f["sha256"], "result": answer_check.verdict(r),
            "on": a["on"], "date": a["date"], "backend": backend}
    return [f"{a['record']}: {k} is {r.get(k)}, want {v}" for k, v in want.items() if r.get(k) != v] \
        + ([] if a["result"] == r.get("result") else [f"the list says {a['result']}, the record {r.get('result')}"])


def twice(values) -> list[str]:
    values = list(values)
    return sorted({v for v in values if values.count(v) > 1})


def validate(d: dict) -> list[str]:
    """The list against itself, the read bits and the answer records. Nothing is generated from a list that fails."""
    errors = []
    known = json.loads(model_files.BITS_FILE.read_text())
    errors += [f"{i}: listed twice" for i in twice(m["id"] for m in d["models"])]
    errors += [f"{b}: two models of one base" for b in twice(m["base"].lower() for m in d["models"])]
    errors += [f"{r}: a file listed twice" for r in twice(ref_of(f) for m in d["models"] for f in m["files"])]
    keys = set(json.loads(SCHEDULE.read_text())["devices"])
    errors += [f"device {k}: not in the schedule" for k in d["devices"] if k not in keys]
    errors += [f"device {k}: both with rows and without" for k in set(d["devices"]) & set(d["devices_without_rows"])]
    for k in keys & set(d["devices"]):
        at = json.loads(SCHEDULE.read_text())["devices"][k]["platform"]
        if d["devices"][k]["platform"] != {"iphone": "ios"}.get(at, at):
            errors.append(f"device {k}: {d['devices'][k]['platform']} here, {at} in the schedule")
    errors += [f"device {k}: scheduled, and neither in devices nor in devices_without_rows"
               for k in sorted(keys - set(d["devices"]) - set(d["devices_without_rows"]))]
    errors += [f"device {k}: platform {v['platform']}" for k, v in d["devices"].items() if v["platform"] not in PLATFORMS]
    for m in d["models"]:
        where = m["id"]
        if not m["why"] or set(m["why"]) - WHY:
            errors.append(f"{where}: why is {m['why']}, want some of {sorted(WHY)}")
        for k in ("name", "base", "released", "added", "licence"):
            if not m.get(k):
                errors.append(f"{where}: no {k}")
        if not isinstance(m.get("weekly_round"), bool):
            errors.append(f"{where}: weekly_round is true or false")
        if m.get("retired") and not (m["retired"].get("date") and m["retired"].get("reason")):
            errors.append(f"{where}: retired needs a date and a reason")
        errors += [f"{where}: skip names the device {k}, not in the list" for k in m["skip"] if k not in d["devices"]]
        errors += [f"{where}: skip {k} has no reason" for k, v in m["skip"].items() if not v]
        agreed = model_files.agreed(m["files"], known)
        in_set = {ref_of(f): s for s, slots in agreed.items() for v in slots.values() for f in v}
        for f in m["files"]:
            r = ref_of(f)
            if f["runtime"] not in model_files.RUNTIMES or re.search(r"[\s,]", r):
                errors.append(f"{where}: {r}: runtime {f['runtime']}, or a name a table line cannot hold")
                continue
            split = re.search(r"-of-(\d{5})\.gguf$", f["file"])
            if f["shards"] != (int(split[1]) if split else 1):
                errors.append(f"{where}: {r}: {f['shards']} shards listed")
            if f["sha256"] not in known:
                errors.append(f"{where}: {r}: its bits were never read (models/file-bits.json)")
                continue
            if known[f["sha256"]]["format"] != model_files.FORMATS[f["runtime"]]:
                errors.append(f"{where}: {r}: a {f['runtime']} file whose bits are of a {known[f['sha256']]['format']} file")
            if f["set"] != in_set.get(r):
                errors.append(f"{where}: {r}: listed in set {f['set']}, its bits say {in_set.get(r)}")
            if not re.fullmatch(r"[0-9a-f]{40}", f["revision"]) or f["bytes"] <= 0 or f["shards"] < 1:
                errors.append(f"{where}: {r}: needs a 40-digit revision, bytes and shards")
            for backend in f.get("answers") or {}:
                errors += [f"{where}: {r}: {e}" for e in record_errors(f, backend)]
            others = [x["base"] for x in d["models"] if x is not m and model_files.own_name(f["runtime"], f["repo"], x["base"])]
            named = model_files.own_name(f["runtime"], f["repo"], m["base"])
            if others or not (named or f["repo"] in m.get("litert_repos", [])):
                errors.append(f"{where}: {r}: the repo's name is {'that of ' + others[0] if others else 'not this model'}")
        for s in model_files.SETS:
            for r in model_files.RUNTIMES:
                slot = (m["sets"].get(s) or {}).get(r)
                have = [ref_of(f) for f in members(m, s, r)]
                if have and (not isinstance(slot, list) or sorted(slot) != sorted(have)):
                    errors.append(f"{where}: set {s} {r} does not name exactly the files that are in it")
                if not have and not (isinstance(slot, dict) and slot.get("missing")):
                    errors.append(f"{where}: set {s} {r}: no file and no reason")
    if not errors:
        ids = {}
        for p in ("mac", "ios"):
            for f in platform_rows(d, p)[1]:
                ids.setdefault(catalog_id(f, compiled_ids()), set()).add(ref_of(f))
        errors += [f"catalog id {i} means {len(v)} files" for i, v in ids.items() if len(v) > 1]
    return errors


def check(d: dict) -> list[str]:
    errors = validate(d)
    if errors:
        return errors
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
    return {"models": len(d["models"]), "with_a_complete_set": len(set().union(*full.values())),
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
    p.add_argument("records", nargs="+", type=Path, help="records of scripts/answer_check.py, inside this repo")
    p = sub.add_parser("intake")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("licence")
    p.add_argument("base")
    p.add_argument("--note", required=True, help="what the text allows, after reading all of it")
    a = ap.parse_args()
    d, today = load(), datetime.datetime.now(datetime.timezone.utc).date().isoformat()  # the Hub's day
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
        read, well = intake(d, today, a.dry_run)
        for m in read:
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
        for path in a.records:
            r = json.loads(path.read_text())
            hit = [f for m in d["models"] for f in m["files"] if ref_of(f) == r["ref"] and f["sha256"] == r["sha256"]]
            if len(hit) != 1:
                print(f"{path}: {r['ref']} with content {r['sha256'][:12]} is not in the list", file=sys.stderr)
                return 2
            hit[0].setdefault("answers", {})[r["backend"]] = {"result": answer_check.verdict(r), "on": r["on"], "date": r["date"],
                                                              "record": str(path.resolve().relative_to(ROOT))}
    errors = validate(d)
    if errors:
        print("\n".join(["nothing written:", *errors]), file=sys.stderr)
        return 1
    save(d)
    for path, text in generated(d).items():
        model_files.write_text(path, text)
    return int(a.cmd == "intake" and not well)


if __name__ == "__main__":
    sys.exit(main())
