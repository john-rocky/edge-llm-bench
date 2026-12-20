#!/usr/bin/env python3
"""The one list of the models this bench follows: models/tracked-models.json.

    python3 scripts/model_list.py check              # the list against itself, the weekly tables and what it generates
    python3 scripts/model_list.py counts             # how many models, how many complete same-bits sets
    python3 scripts/model_list.py gaps               # the same-bits GGUF and MLX files to make for models of interest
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
import copy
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
CATALOG = ROOT / "models" / "extra-catalog.json"
SCHEDULE = ROOT / "ops" / "dashboard-v1" / "schedule.json"
WEEKLY = ROOT / "matrices" / "dashboard-text-v1.cells"
PLATFORMS = ("mac", "ios", "android")
WHY = {"weekly-v1", "core", "aa-phone", "aa-desktop", "named", "pipeline"}
# the models whose same-bits files the bench makes and hosts (user 2026-12-20: only models of interest): every why but
# `pipeline`; `named` = a model a team member asked for by name
INTEREST = WHY - {"pipeline"}
# the text row first: its answer is read before the rate of the forced-length row is used
TASKS = {"mac": ("long-context-1024-gen256", "native-benchmark-1024x256"),
         "ios": ("long-context-1024-gen256", "native-benchmark-1024x256"),
         "android": ("long-context-1024-gen256",)}
HEAVY_BYTES = 2_000_000_000  # a row of a larger file rests first
# sha256 of the normalized terms: Apache-2.0 from "terms and conditions for use" to "end of terms and conditions";
# MIT from "permission is hereby granted" to the end
APACHE_APPENDIX = "97aac86c586234618bc10d5c8a47c91e1189e12bfa685541442978322621b8fb"  # its placeholder copyright line as published
LICENCE_FILE = re.compile(r"licen[sc]|copying|copyright|terms|polic|eula|acceptable|usage|notice|agreement|restrict|aup|"
                          r"(^|[/_-])use([/._-]|$)", re.I)
# Copyright holders whose licence lines a person has read; a line naming any other holder sends the text to a person,
# who adds the holder here after reading it.
KNOWN_HOLDERS = {"alibaba cloud", "xhtoken"}
STANDARD_LICENCES = {
    "apache-2.0": "9d6ffee88fef15058256aa822373d159664de97cc7f3b5de14dfde903d7278f3",
    "mit": "0cf21bdfd1964a97a8615e128534845826afbc887edc95aa5c925cbf64386b5c",
}
BASE_NAME = re.compile(r"[-_]base([-_]|$)", re.I)


def load() -> dict:
    return json.loads(LIST.read_text())


def save(d: dict) -> None:
    d["models"].sort(key=lambda m: (m["params_b"] or 0, m["base"].lower()))  # from the Hub, not from arrival
    model_files.write_text(LIST, json.dumps(d, indent=1, ensure_ascii=False) + "\n")


def ref_of(f: dict) -> str:
    return f"{f['repo']}/{f['file']}".rstrip("/")


# ---------------------------------------------------------------- adding a model
def standard_licence(raw: bytes) -> str | None:
    """apache-2.0 or mit when the text is exactly that licence, nothing added or cut; else None. Lines before the terms
    may only be the title, a version, a URL or a copyright line."""
    text = raw.decode("utf-8", "replace")
    if re.search(r"~~|<(del|s|strike)>", text, re.I):
        return None  # struck-out words the comparison below would not see
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    word = r"([A-Z][A-Za-z0-9&']*|[a-z0-9]+([-_.][a-z0-9]+)+|[a-z]*\d[a-z0-9]*|and|the|of|its|affiliates|contributors|authors)"
    owner = re.compile(r"(?i:copyright|\(c\)|©)( (\(c\)|©))* \d{4}([-–, ]+\d{4})*,? "
                       + word + "( " + word + r"){0,8}(,? (?i:inc|ltd|co|corp|llc|gmbh|ag|sa|bv)\.?)?\.?")
    if any(not x.isascii() and not owner.match(x) for x in lines):
        return None  # words the comparison below would not see
    def odd(x: str) -> bool:
        """True unless the copyright line names a holder a person has read before (KNOWN_HOLDERS)."""
        holder = re.sub(r"^((?i:copyright)|\(c\)|©|\d{4}|[-–,\s])+", "", x)
        holder = re.sub(r"[.\s]*((?i:all rights reserved)\.?)?\s*$", "", holder)
        return holder.lower() not in KNOWN_HOLDERS
    if any(owner.match(x) and odd(x) for x in lines):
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
        held = any(owner.fullmatch(x.strip()) for x in text[:m.start()].splitlines())
        return "mit" if same and held and plain(text[:m.start()]) else None
    return None


def read_licence(base: str, today: str) -> dict:
    """The licence of the model's own repo. `read` is set only when the repo's licence file is a standard Apache-2.0 or
    MIT text. A Hub tag naming one of those two, with no file in the repo, gives `declared`: enough to measure files
    others published, not to make or host one. A sentence of the card or README naming one of them is read by a person
    and recorded with `licence --note` (quoted, with the revision). Anything else waits for a person."""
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
    if not LICENCE_FILE.search(file):
        out["note"] = f"{file} stands where a licence file would: a person reads it first"
    out.update(file=f"{base}/{file}", texts=dict.fromkeys(texts))  # a text that does not open stays null
    raws = {}
    for n in texts:
        try:
            with model_bits.open_hub(f"{model_bits.HUB}/{base}/resolve/{info['sha']}/{urllib.parse.quote(n)}") as r:
                raws[n] = r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (401, 403):
                raise  # 404 included: the next intake reads it again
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


@functools.lru_cache(None)
def records() -> dict:
    """{(ref, content, runtime): {backend: answer}} from results/answer-check; the newest record of a backend counts."""
    out: dict = {}
    for path in sorted(ROOT.glob("results/answer-check/*/*.json"), key=lambda p: (p.parent.name, p.name)):
        r = json.loads(path.read_text())
        out.setdefault((r.get("ref"), r.get("sha256"), r.get("runtime")), {})[r.get("backend")] = {
            "result": answer_check.verdict(r), "on": r.get("on"), "date": r.get("date"),
            "record": str(path.relative_to(ROOT))}
    return out


def stored_answers(f: dict) -> dict:
    """{backend: answer} from every record of this content and runtime, under any name: a failing record wins, else the
    first passing one by path."""
    out: dict = {}
    for (_, sha, runtime), got in sorted(records().items(), key=lambda kv: str(kv[0])):
        if sha == f["sha256"] and runtime == f["runtime"]:
            for backend, a in got.items():
                if backend not in out or (a["result"] == "fail" and out[backend]["result"] != "fail"):
                    out[backend] = a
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


def add(d: dict, base: str, why: list[str], name: str | None, today: str, litert_repos=None, quiet=False,
        exclude=frozenset()) -> dict:
    """`litert_repos`: the LiteRT-LM repos that hold this model under another name; None keeps the ones listed before
    (the add command), a list replaces them (intake, which knows what is published now)."""
    known = json.loads(model_files.BITS_FILE.read_text()) if model_files.BITS_FILE.exists() else {}
    hub_info = model_bits.hub_json(f"models/{base}")
    base = hub_info["id"]  # the Hub's own spelling, also after a rename
    entry = next((m for m in d["models"] if m["base"].lower() == base.lower()), None)
    params_now = (hub_info.get("safetensors") or {}).get("total")
    if entry is not None and params_now:
        entry["params_b"] = round(params_now / 1e9, 2)
    litert = sorted((entry or {}).get("litert_repos", []) if litert_repos is None else set(litert_repos))
    keep = {ref_of(f) for f in (entry or {}).get("files", [])}
    found = model_files.line_up(base, known, (lambda s: None) if quiet else lambda s: print(s, file=sys.stderr, flush=True),
                                litert, keep, exclude)
    model_files.write_text(model_files.BITS_FILE, json.dumps(dict(sorted(known.items())), indent=1) + "\n")
    if entry is None:
        info = model_bits.hub_json(f"models/{base}")
        params = (info.get("safetensors") or {}).get("total")
        taken = {m["id"] for m in d["models"]}
        own = base.split("/")[1].lower()
        entry = {"id": own if own not in taken else base.lower().replace("/", "--"), "name": name or base.split("/")[1], "base": base,
                 "released": info["createdAt"][:10], "params_b": round(params / 1e9, 2) if params else None,
                 "why": [], "added": today, "licence": {**read_licence(base, today),
                                                        "history": d.get("licence_readings", {}).get(base.lower(), [])},
                 "thinking": None, "files": [],
                 "sets": {}, "skip": {}, "weekly_round": False}
        d["models"].append(entry)
    now = read_licence(base, today)
    if True:
        if any(now[k] != entry["licence"].get(k) for k in ("texts", "file", "tag")) or entry["licence"].get("history") \
                and not (entry["licence"].get("read") or entry["licence"].get("declared")):
            # another text: what was read before does not cover it; a reading of these very texts does
            seen = [*entry["licence"].get("history", []), {k: v for k, v in entry["licence"].items() if k != "history"}]
            again = next((h for h in seen if all(h.get(k) == now[k] for k in ("texts", "file", "tag"))
                          and (h.get("read") or h.get("declared"))), None)
            entry["licence"] = {**(again or now), "history": [h for h in seen if h.get("read") or h.get("declared")]}
    entry["why"] = sorted(set(entry["why"]) | set(why))
    entry["files"] = merge_files(entry["files"], found["files"])
    entry["sets"] = found["sets"]
    entry["unread"] = found["unread"]
    if litert or litert_repos is not None:
        entry["litert_repos"] = litert
    return entry


# Intake is a function of the Hub and of what people wrote (the models added by hand, intake_skip, retirements, licence
# readings, answer records); it keeps nothing of its own between runs. Each run: every published .litertlm of the two
# accounts is either left out by a rule read now (last committed before LIST_BEGAN, a skipped or base-checkpoint base, a
# retired model, a card that is not a text model's) or belongs to the base its card names; the models are those added
# by hand plus those bases; every one is read from the Hub; the run succeeds when every published file that is not left
# out is in the list by name or content or is unreadable for a lasting reason, and the list passes its checks.
TRANSIENT = ("HTTPError", "Connection", "URLError", "TimeoutError", "RemoteDisconnected")


LIST_BEGAN = "2026-12-01"  # a file last committed before this day was published before the list began: left out
dated: dict[str, str] = {}  # {ref: the day of its last commit}, filled by published()


def published() -> tuple[dict, dict]:
    """({ref: content} of every .litertlm on the two accounts, {repo: its card's one base, "" when none or several, None when not a text model})."""
    hub, base_of, text = {}, {}, set()
    dated.clear()
    for author in model_files.LITERT_ORGS:
        fields = "".join(f"&expand[]={x}" for x in ("sha", "tags", "siblings", "pipeline_tag"))
        for m in model_bits.hub_pages(f"models?author={author}&limit=1000{fields}"):
            runs = {x["rfilename"] for x in m["siblings"] if x["rfilename"].endswith(".litertlm")
                    and not model_files.TARGETED.search(x["rfilename"])}
            if not runs:
                continue
            tree = model_bits.hub_pages(f"models/{m['id']}/tree/{m['sha']}?recursive=true&expand=true")
            files = {x["path"]: (x.get("lfs") or {}).get("oid") for x in tree if x["path"] in runs}
            dated.update({f"{m['id']}/{x['path']}": ((x.get("lastCommit") or {}).get("date") or "")[:10]
                          for x in tree if x["path"] in runs})
            if set(files) != runs or not all(files.values()):
                raise ValueError(f"{m['id']}: its listing and its tree differ: run the intake again")
            hub.update({f"{m['id']}/{p}": o for p, o in files.items()})
            bases = [t.split(":", 1)[1] for t in m["tags"] if re.fullmatch(r"base_model:[^:]+/[^:]+", t)]
            # None: not a text model, so its files are compared with the list but never taken in as new
            base_of[m["id"]] = bases[0] if len(bases) == 1 else ""
            if m.get("pipeline_tag") == "text-generation":
                text.add(m["id"])
    return hub, base_of, text


def intake(d: dict, today: str, dry_run: bool) -> tuple[list[dict], bool]:
    """(the models the reading changed, whether nothing is left to do). See the comment above."""
    hub, base_of, text = published()
    repo_of = lambda r: "/".join(r.split("/")[:2])  # noqa: E731
    retired = [x["base"] for x in d["models"] if x.get("retired")]
    skip = {k.lower(): v for k, v in d["intake_skip"].items()}

    def rule(repo: str) -> str | None:
        """Why a repo's files are left out now, or None."""
        base = base_of[repo]
        if repo not in text:
            return "not a text model's card"
        if base.lower() in {b.lower() for b in retired} or any(model_files.own_name("litert-lm", repo, b) for b in retired):
            return "a retired model"
        if base and (skip.get(base.lower()) or BASE_NAME.search(base)):
            return skip.get(base.lower()) or "a base checkpoint, no chat to check"
        return None
    left = {r for r in hub if (dated.get(r) and dated[r] < LIST_BEGAN) or rule(repo_of(r))}  # bring no model in
    # files no model may take: those of a retired model, a skipped base or a base checkpoint (an old file, or one on a
    # card that is not a text model's, still belongs to the model it is a conversion of)
    refused = {r for r in hub if rule(repo_of(r)) not in (None, "not a text model's card")}
    by_hand = [x for x in d["models"] if set(x.get("why", [])) - {"pipeline"} and not x.get("retired")]
    bases = {x["base"].lower(): x["base"] for x in by_hand}
    for r in sorted(set(hub) - left):
        b = base_of[repo_of(r)]
        if b:
            bases.setdefault(b.lower(), b)
    loose = sorted(r for r in set(hub) - left if not base_of[repo_of(r)])
    gone = [x for x in d["models"] if x["base"].lower() not in bases and not x.get("retired")]
    if dry_run:
        for x in gone:
            print(f"{x['base']}: no card names it now and no person added it: would leave the list")
        for b in sorted(set(bases) - {x["base"].lower() for x in d["models"]}):
            print(f"{bases[b]}: would be read")
        return [], not loose
    readings = d.setdefault("licence_readings", {})
    for x in gone:  # what a person read of its licence is kept for its return
        lic = x.get("licence") or {}
        readings[x["base"].lower()] = [h for h in [*lic.get("history", []), lic] if h.get("read")]
        d["models"].remove(x)
        print(f"{x['base']}: no card names it now and no person added it: left the list", flush=True)
    changed, broken, touched = [], [], set()
    for key, base in sorted(bases.items()):
        mine = next((x for x in d["models"] if x["base"].lower() == key), None)
        was = json.dumps(mine, sort_keys=True)
        repos = sorted(r for r, b in base_of.items() if b and b.lower() == key and not rule(r))
        theirs = {r for r in hub if base_of[repo_of(r)] and base_of[repo_of(r)].lower() != key}  # another base's card
        try:
            hand = mine is not None and set(mine.get("why", [])) - {"pipeline"}
            m = add(d, base, [] if hand else ["pipeline"], None, today, repos, quiet=True, exclude=refused | theirs)
        except (OSError, ValueError) as e:  # the Hub failed under the reading: this run cannot finish
            broken.append(f"{base}: not read ({type(e).__name__}: {e})")
            continue
        for u in m["unread"]:
            if u.get("error", "HTTPError").startswith(TRANSIENT):
                broken.append(f"{u['ref']}: the Hub did not give it ({u['error'][:80]})")
        touched.add(m["base"].lower())
        if json.dumps(m, sort_keys=True) != was:
            changed.append(m)
    for x in d["models"]:
        if not x.get("retired") and x["base"].lower() not in touched and set(x.get("why", [])) - {"pipeline"}:
            broken.append(f"{x['base']}: added by a person and not reached by its own reading (renamed on the Hub?): "
                          f"a person updates the list")
    if not broken:  # a pipeline model no reading reached now (its base was renamed): the renamed one stands for it
        for x in [x for x in d["models"] if not x.get("retired") and x["base"].lower() not in touched
                  and not set(x.get("why", [])) - {"pipeline"}]:
            d["models"].remove(x)
            print(f"{x['base']}: no reading reached it now: left the list", flush=True)
    listed = {ref_of(f) for x in d["models"] for f in x["files"]} | {u["ref"] for x in d["models"] for u in x["unread"]
                                                                      if not u.get("error", "HTTPError").startswith(TRANSIENT)}
    shas = {f["sha256"] for x in d["models"] for f in x["files"]}
    open_refs = sorted(r for r in set(hub) - left if r not in listed and hub[r] not in shas)
    for r in loose:
        print(f"{r}: its card does not name one base model: tried again by the next intake", file=sys.stderr)
    for r in open_refs:
        print(f"{r}: published, not in the list", file=sys.stderr)
    if not broken:  # the LiteRT-LM files as published at the end of the run: a file replaced under the reading
        after, base_after, _ = published()
        broken += [f"{ref_of(f)}: replaced on the Hub during this run" for x in d["models"] if not x.get("retired")
                   for f in x["files"] if f["runtime"] == "litert-lm" and after.get(ref_of(f)) != f["sha256"]]
        broken += [f"{r}: its card changed during this run" for r in sorted(base_of) if base_after.get(r) != base_of[r]]
        for x in d["models"]:
            if not x.get("retired"):
                now = read_licence(x["base"], today)
                if any(now[k] != (x.get("licence") or {}).get(k) for k in ("texts", "file", "tag")):
                    broken.append(f"{x['base']}: its licence or policy texts changed during this run")
    errors = broken + validate(d) + coverage(d)
    for e in errors[:20]:
        print(f"not finished: {e}", file=sys.stderr)
    return changed, not loose and not open_refs and not errors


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
    """The file a row runs: one that passed the answer check. For LiteRT-LM a plain file first, as the weekly tables run:
    a GPU build made for one engine version fails to load on another (Mac, v0.21.0 and a v0190 build, 2026-12-19)."""
    failed = {f["sha256"] for f in m["files"] if any(a["result"] == "fail" for a in f["answers"].values())} \
        | {sha for (_, sha, _), got in records().items() if any(a["result"] == "fail" for a in got.values())}
    files = [f for f in members(m, s, runtime) if passed(f) and f["sha256"] not in failed]  # also under another name
    if runtime == "litert-lm":
        files.sort(key=lambda f: ("gpu" in f["file"].lower(), f["file"]))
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
    """The Android GPU build the weekly table names, so both tables move together. A beside=<tag> line names the newer
    release it runs next to its pinned row (docs/dashboard-cells-v1.md), not the table's build."""
    builds = {m[1] for line in WEEKLY.read_text().splitlines()
              if " beside=" not in line and (m := re.match(r"android .* engine-build=(\S+)", line))}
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
        if m.get("retired"):
            continue
        if weekly is not None and m["weekly_round"] != weekly:
            if weekly:  # a followed file runs each round, the model in the weekly round or not
                lines += follow_rows(m, platform)
            continue
        states = {s: set_state(m, s) for s in model_files.SETS}
        if "complete" not in states.values():
            lines += ["", f"# --- {m['name']}: no complete set. " + "; ".join(f"{s} {v}" for s, v in states.items())
                      + (f". No file is made for it: {m['not_made']}" if m.get("not_made") else "")]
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
        if weekly is not False:
            lines += follow_rows(m, platform, {ref_of(f) for f in used})
    return lines, used


def follow_id(ref: str) -> str:
    """The catalog id of a followed file: its Hub reference without the extension."""
    return re.sub(r"\.litertlm$", "", ref)


def follow_rows(m: dict, platform: str, taken: frozenset = frozenset()) -> list[str]:
    """Rows of the LiteRT-LM files a model follows on this platform: each round, on the GPU, whatever their bits, so a
    rebuilt file is measured again on every engine version. No other runtime runs beside them: these are not same-bits
    rows. `taken`: refs a same-bits row of the table already runs, left out here so no cell is written twice. A model
    of 3B parameters or more rests before each row (matrices/README.md, Conventions)."""
    refs = [x["ref"] for x in m.get("follow", []) if platform in x["on"] and x["ref"] not in taken]
    if not refs:
        return []
    rest = ["cooldown=300"] if (m["params_b"] or 0) >= 3 else []
    lines = ["", f"# --- {m['name']}: followed LiteRT-LM files, GPU, every engine version ---"]
    for task in TASKS[platform]:
        for ref in refs:
            repo, file = ref.rsplit("/", 1)
            if platform == "android":
                lines.append(" ".join(["android", "litert-lm", repo, task, "backend=gpu", f"engine-build={gpu_build()}",
                                       *rest, f"file={file}", "context-tokens=2048"]))
            else:
                lines.append(" ".join([platform, "litert-lm", follow_id(ref), task, "runs=4", *rest, "context-tokens=2048"]))
    return lines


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
            if f["runtime"] in ("llama.cpp", "litert-lm") and m["thinking"] is not None:  # the setting every arm runs with
                e["chatTemplateThinking"] = m["thinking"]
            out.setdefault(f["runtime"], []).append(e)
    for m in d["models"]:
        for x in m.get("follow", []):
            i = follow_id(x["ref"])
            if m.get("retired") or not set(x["on"]) & {"mac", "ios"} or i in seen or i in compiled.values():
                continue
            seen.add(i)
            repo, file = x["ref"].rsplit("/", 1)
            e = {"id": i, "displayName": f"{m['name']} ({file})", "quantization": f"as the file name says ({file})",
                 "hfRepoId": repo, "hfFilePatterns": [file], "primaryFile": file}
            if m["params_b"]:
                e["parameterCountB"] = m["params_b"]
            if m["thinking"] is not None:
                e["chatTemplateThinking"] = m["thinking"]
            out.setdefault("litert-lm", []).append(e)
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
        or any(model_id == i or model_id.startswith(i + "/") for i in m.get("weekly_ids", [])) \
        or any(model_id in (follow_id(x["ref"]), x["ref"].rsplit("/", 1)[0]) for x in m.get("follow", []))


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
    errors += [f"make_skip {k}: needs the reason as text" for k, v in d.get("make_skip", {}).items()
               if not isinstance(v, str) or not v.strip()]
    errors += [f"{r}: a file listed twice" for r in twice(ref_of(f) for m in d["models"] if not m.get("retired")
                                                          for f in m["files"])]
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
        if "not_made" in m and not (isinstance(m["not_made"], str) and m["not_made"].strip()):
            errors.append(f"{where}: not_made needs its reason as text")
        for x in m.get("litert_repos", []):
            if model_files.made_repo(x):
                errors.append(f"{where}: litert_repos names {x}, a repo made for the bench, which holds no LiteRT-LM file")
        own = {x for x in {f["repo"] for f in m["files"] if f["runtime"] == "litert-lm"} | set(m.get("litert_repos", []))
               if not model_files.made_repo(x)}
        for x in m.get("follow", []):
            ref, on = x.get("ref", ""), x.get("on", [])
            if not re.fullmatch(r"[\w.-]+/[\w.-]+/[\w.-]+\.litertlm", ref):
                errors.append(f"{where}: follow {ref!r} is not ORG/REPO/FILE.litertlm")
            elif ref.rsplit("/", 1)[0] not in own:
                errors.append(f"{where}: follow {ref} is in a repo that holds none of this model's LiteRT-LM files")
            if not on or not set(on) <= set(PLATFORMS):
                errors.append(f"{where}: follow {ref} names platforms {on}, not some of {list(PLATFORMS)}")
            meant = {v: f"{r}/{f}" for (r, f), v in compiled_ids().items()}.get(follow_id(ref))
            if meant is not None and meant != ref and set(on) & {"mac", "ios"}:
                errors.append(f"{where}: follow {ref}: its id {follow_id(ref)} already means {meant} in the app's catalog")
        errors += [f"{where}: follows {r} twice" for r in twice(x.get("ref") for x in m.get("follow", []))]
        agreed = model_files.agreed(m["files"], known)
        in_set = {ref_of(f): s for s, slots in agreed.items() for v in slots.values() for f in v}
        for f in m["files"]:
            r = ref_of(f)
            if f["runtime"] not in model_files.RUNTIMES or re.search(r"[\s,#]", r):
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
            if f.get("answers", {}) != stored_answers(f):
                errors.append(f"{where}: {r}: its answers are not what results/answer-check holds: run write")
            others = [x["base"] for x in d["models"] if x is not m and model_files.own_name(f["runtime"], f["repo"], x["base"])]
            named = model_files.own_name(f["runtime"], f["repo"], m["base"])
            if f["repo"] == model_files.MADE_REPO:  # made for this bench: the folder carries the model's name
                if not (f["runtime"] == "llama.cpp" and model_files.made_file(f["file"], m["base"])):
                    errors.append(f"{where}: {r}: a file of {model_files.MADE_REPO} must be a GGUF in the folder "
                                  f"{m['base'].split('/')[1]}/")
            elif model_files.made_repo(f["repo"]):  # an MLX folder made for this bench
                want = f"{model_files.MADE_MLX_OWNER}/{m['base'].split('/')[1]}-MLX-{f['set']}"
                if f["runtime"] != "mlx-swift" or f["repo"] != want:
                    errors.append(f"{where}: {r}: an MLX repo made for the bench must be {want}, as named by its set")
            elif others or not (named or f["repo"] in m.get("litert_repos", [])):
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


def coverage(d: dict) -> list[str]:
    errors = []
    for path in weekly_tables():
        for n, line in enumerate(path.read_text().splitlines(), 1):
            parts = line.split()
            # the list follows the three runtimes of the same-bits sets; a row of another runtime (core-ai, uzu, ...) is
            # another table's matter
            if len(parts) > 3 and not line.startswith("#") and parts[1] in model_files.RUNTIMES \
                    and not any(covers(m, parts[2]) for m in d["models"]):
                errors.append(f"{path.name}:{n}: {parts[2]} is measured weekly and is in no model of the list")
    return errors


def check(d: dict) -> list[str]:
    errors = validate(d)
    if errors:
        return errors
    errors += coverage(d)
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


def gaps(d: dict) -> list[dict]:
    """The same-bits files this bench would make: a set of a model of interest (`INTEREST`, never `pipeline` alone) whose
    licence text was read and that `make_skip` does not name, where a LiteRT-LM file is listed and llama.cpp or MLX
    has no file (a row still needs the answer checks of both sides).
    A tied head stores the embedding's width, so a w4e8 set of a tied model cannot be made in GGUF or MLX and is left out.
    A model counts as tied when one of its GGUF or MLX files was read with a tied head: a sign taken from conversions,
    not from the source's config, so a model with no such file is tried and its made file is read like any other."""
    known = json.loads(model_files.BITS_FILE.read_text()) if model_files.BITS_FILE.exists() else {}
    skip = {k.lower() for k in d.get("make_skip", {})}
    out = []
    for m in d["models"]:
        if (m.get("retired") or not set(m["why"]) & INTEREST or not m["licence"].get("read")
                or m["base"].lower() in skip):
            continue
        # tied when a GGUF or MLX file of the model, of any set, was read with a tied head
        tied = any(known.get(f["sha256"], {}).get("tied_head") for f in m["files"] if f["runtime"] != "litert-lm")
        for s in model_files.SETS:
            lit = members(m, s, "litert-lm")
            if not lit:
                continue
            for r in ("llama.cpp", "mlx-swift"):
                if members(m, s, r) or (s == "w4e8" and tied):
                    continue
                out.append({"id": m["id"], "base": m["base"], "set": s, "runtime": r, "against": ref_of(lit[0]),
                            "why": m["why"]})
    return out


def say(m: dict) -> None:
    print(f"{m['id']}: " + "; ".join(f"{s} {set_state(m, s)}" for s in model_files.SETS)
          + f"; licence {'ok' if licence_ok(m) else 'NOT READ'}: {m['licence']['note']}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("check", "counts", "gaps", "write"):
        sub.add_parser(c)
    p = sub.add_parser("add")
    p.add_argument("base")
    p.add_argument("--why", action="append", required=True, choices=sorted(WHY))
    p.add_argument("--name")
    p = sub.add_parser("answer")
    p.add_argument("records", nargs="+", type=Path, help="records of scripts/answer_check.py, inside this repo")
    p = sub.add_parser("intake", help="propose: what the Hub would add to or change in the list; writes nothing")
    p.add_argument("--dry-run", action="store_true", help="list the bases only, without reading them")
    p.add_argument("--out", type=Path, help="the proposal as JSON, outside the repository (default: stdout)")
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
    if a.cmd == "gaps":
        print(json.dumps(gaps(d), indent=1))
        return 0
    if a.cmd == "add":
        m = add(d, a.base, a.why, a.name, today)
        say(m)
    if a.cmd == "intake":  # a proposal only: a person adds a model with the add command
        if a.out and a.out.resolve().is_relative_to(ROOT.resolve()):
            print(f"{a.out}: the proposal is written outside the repository", file=sys.stderr)
            return 2
        before ={x["base"]: json.dumps(x, sort_keys=True) for x in d["models"]}
        trial = copy.deepcopy(d)
        read, well = intake(trial, today, a.dry_run)
        after = {x["base"]: x for x in trial["models"]}
        proposal = {"finished": well, "new": sorted(set(after) - set(before)), "gone": sorted(set(before) - set(after)),
                    "changed": sorted(b for b in set(after) & set(before) if json.dumps(after[b], sort_keys=True) != before[b]),
                    "models": {x["base"]: {"sets": {s: set_state(x, s) for s in model_files.SETS},
                                           "licence": licence_ok(x)} for x in read}}
        text = json.dumps(proposal, indent=1, ensure_ascii=False) + "\n"
        a.out.write_text(text) if a.out else print(text)
        return 0 if well else 1
    if a.cmd == "licence":
        m = next((m for m in d["models"] if m["base"] == a.base), None)
        if m is None:
            print(f"{a.base} is not in the list", file=sys.stderr)
            return 2
        m["licence"].update(read=today, note=a.note)
    if a.cmd == "answer":
        known_refs = {(ref_of(f), f["sha256"]) for x in d["models"] for f in x["files"]}
        for path in a.records:
            r = json.loads(path.read_text())
            if (r["ref"], r["sha256"]) not in known_refs or not path.resolve().is_relative_to(ROOT / "results" / "answer-check"):
                print(f"{path}: {r['ref']} with content {r['sha256'][:12]}: not a listed file, or not under "
                      f"results/answer-check", file=sys.stderr)
                return 2
    for f in (f for x in d["models"] for f in x["files"]):
        f["answers"] = stored_answers(f)
    errors = validate(d)
    if errors:
        print("\n".join(["nothing written:", *errors]), file=sys.stderr)
        return 1
    save(d)
    for path, text in generated(d).items():
        model_files.write_text(path, text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
