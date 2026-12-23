#!/usr/bin/env python3
"""Selftest of scripts/model_bits.py, model_files.py and model_list.py: no network, no model, no device.

Small GGUF and safetensors files with known bits are written to a temporary folder and read back; the set rule, the
name rule and the list's checks are run on cases made to fail. Exit 1 on the first wrong answer.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import struct
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answer_check as ac  # noqa: E402
import model_bits as mb  # noqa: E402
import model_files as mf  # noqa: E402
import model_list as ml  # noqa: E402
import validate_cells as vc  # noqa: E402


def eq(got, want, what: str) -> None:
    if got != want:
        sys.exit(f"FAIL {what}: got {got!r}, want {want!r}")
    print(f"ok   {what}")


def gguf(path: Path, tensors: list[tuple[str, list[int], int]], numbers: dict[str, int] | None = None,
         arch: str = "toy") -> None:
    def s(t: str) -> bytes:
        return struct.pack("<Q", len(t)) + t.encode()

    kv = [s("general.architecture") + struct.pack("<I", 8) + s(arch),
          s("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 2) + s("a") + s("b"),
          s("tokenizer.ggml.scores") + struct.pack("<IIQ", 9, 6, 2) + struct.pack("<2f", 0, 1)]
    kv += [s(k) + (struct.pack("<If", 6, v) if isinstance(v, float) else struct.pack("<II", 4, v))
           for k, v in (numbers or {}).items()]
    body = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(kv)) + b"".join(kv)
    for name, shape, kind in tensors:
        body += s(name) + struct.pack("<I", len(shape)) + struct.pack(f"<{len(shape)}Q", *shape)
        body += struct.pack("<IQ", kind, 0)
    path.write_bytes(body)


def mlx(folder: Path, bits: int, group: int, overrides: dict[str, int], config_bits: int | None = None) -> None:
    folder.mkdir()
    tensors = {}
    for module, shape in (("model.embed_tokens", (1024, 512)), ("model.layers.0.mlp.up_proj", (2048, 512)),
                          ("vision_tower.proj", (2048, 512))):
        b = overrides.get(module, bits)
        tensors[module + ".weight"] = {"dtype": "U32", "shape": [shape[0], shape[1] * b // 32], "data_offsets": [0, 0]}
        for extra in (".scales", ".biases"):
            tensors[module + extra] = {"dtype": "F16", "shape": [shape[0], shape[1] // group], "data_offsets": [0, 0]}
    head = json.dumps(tensors).encode()
    (folder / "model.safetensors").write_bytes(struct.pack("<Q", len(head)) + head)
    quant = {"bits": config_bits or bits, "group_size": group,
             **{m: {"bits": b, "group_size": group} for m, b in overrides.items()}}
    (folder / "config.json").write_text(json.dumps({"model_type": "toy", "quantization": quant}))


def raises(what: str, call, text: str = "") -> None:
    try:
        call()
    except ValueError as e:
        eq(text in str(e), True, what)
    else:
        sys.exit(f"FAIL {what}: no error")


def litertlm_cases() -> None:
    """The rules of read_litertlm, on weights as tflite_weights returns them."""
    places = iter(range(10**6))  # each weight is stored at a place of its own

    def w(shape, width, *readers):
        n = mb.numel(shape)
        return {"key": ("buf", next(places)), "group": "", "name": "t", "shape": shape, "n": n, "width": width, "bits": n * width, "form": f"INT{width}",
                "readers": set(readers)}

    def read(**sections):
        order = list(sections)
        real = mb.litertlm_sections, mb.tflite_weights
        mb.litertlm_sections = lambda src: [{"begin": i, "end": 0, "kind": 3, "items": {"model_type": k}} for i, k in enumerate(order)]
        mb.tflite_weights = lambda src, begin, end: sections[order[begin]]
        src = type("Src", (), {"read": staticmethod(lambda pos, size: b"TFL3")})
        try:
            return mb.read_litertlm(src)
        finally:
            mb.litertlm_sections, mb.tflite_weights = real

    table, fc = [32000, 1024], 9
    body = [w([4096, 1024], 4, fc) for _ in range(400)]
    m = read(tf_lite_embedder=[w(table, 4, mb.OP_GATHER)],
             tf_lite_prefill_decode=[*body, w(table, 8, fc), w([32768, 16], 16, mb.OP_GATHER)])
    eq((m["groups"]["head"]["width"], mf.set_of(m)), ("8", None), "an 8-bit head shows beside a table of positions")
    m = read(tf_lite_embedder=[w(table, 4, mb.OP_GATHER)], tf_lite_prefill_decode=[*body, w(table[::-1], 8, fc)])
    eq(m["groups"]["head"]["width"], "8", "a transposed head is a head")
    raises("large weights in a section of unknown role stop the read",
           lambda: read(tf_lite_embedder=[w(table, 4, mb.OP_GATHER)], tf_lite_prefill_decode=body, other=body), "role")
    raises("a weight no operator reads stops the read", lambda: read(tf_lite_prefill_decode=[w(table, 4)]), "no operator")
    raises("a decoder without a token embedding stops the read", lambda: read(tf_lite_prefill_decode=body), "embedding")


def intake_cases() -> None:
    """The Hub replaced by a table. After each healthy step: no listed file names content its path no longer holds, no
    published readable file is missing, and the intake exits well only when nothing is left."""
    hub = {"litert-community/A": {"a.litertlm": "1"}, "mlboydaisuke/B": {"b.litertlm": "2"}}
    tags = {"litert-community/A": "x/A", "mlboydaisuke/B": "x/B"}
    transient, lasting = {"litert-community/A/a.litertlm"}, set()
    real = mb.hub_pages, ml.add, ml.save, ml.validate
    d = {"models": [], "intake_skip": {}}

    def pages(path: str):
        if "/tree/" in path:
            return [{"path": p, "lfs": {"oid": o}} for p, o in hub["/".join(path.split("/")[1:3])].items()]
        return [{"id": r, "sha": "c", "tags": [f"base_model:{tags[r]}"] if tags.get(r) else [], "pipeline_tag": "text-generation",
                 "siblings": [{"rfilename": p} for p in f]} for r, f in hub.items() if f"author={r.split('/')[0]}&" in path]

    def add(d, base, why, name, today, repos, quiet=False, exclude=frozenset()):
        m = {"base": base, "files": [], "unread": [], "litert_repos": list(repos)}
        for r in repos:
            for p, o in hub.get(r, {}).items():
                ref = f"{r}/{p}"
                if ref in transient:
                    m["unread"].append({"ref": ref, "error": "HTTPError 404"})
                elif ref in lasting:
                    m["unread"].append({"ref": ref, "error": "ValueError: this form is not read"})
                elif o not in {f["sha256"] for f in m["files"]}:
                    m["files"].append({"repo": r, "file": p, "sha256": o, "runtime": "litert-lm", "answers": {}})
        d["models"] = [x for x in d["models"] if x["base"] != base] + [m]
        return m

    def run():
        got, well = ml.intake(d, "2026-01-01", False)
        listed = {(ml.ref_of(f), f["sha256"]) for x in d["models"] for f in x["files"]}
        stale = [r for r, s in listed if hub.get("/".join(r.split("/")[:2]), {}).get(r.split("/", 2)[2]) != s]
        return len(got), well, stale

    with tempfile.TemporaryDirectory() as t:
        mb.hub_pages, ml.add, ml.save, ml.validate = pages, add, lambda d: None, lambda d: []
        sets_of, mf.sets_of = mf.sets_of, lambda files, known: {}  # the fake files have no bits
        coverage, ml.coverage = ml.coverage, lambda d: []  # the fake list covers no real table
        licence, ml.read_licence = ml.read_licence, lambda base, today: dict.fromkeys(("texts", "file", "tag"))
        try:
            eq(run(), (2, False, []), "two new models; a file the Hub did not give leaves work")
            transient.clear()
            eq((run(), run()), ((1, True, []), (0, True, [])), "it is read at the next intake, then nothing is left")
            hub["mlboydaisuke/B"] = {"b.litertlm": "3"}
            eq((run(), run()), ((1, True, []), (0, True, [])), "a file replaced under its name")
            hub["mlboydaisuke/B"] = {"b2.litertlm": "3"}
            eq(run(), (1, True, []), "a file renamed")
            hub["mlboydaisuke/C"], tags["mlboydaisuke/C"] = {"b2.litertlm": "3"}, "x/B"
            eq((run(), run()), ((1, True, []), (0, True, [])), "a copy on the second account adds its repo, no file")
            del hub["mlboydaisuke/B"]
            eq((run(), run()), ((1, True, []), (0, True, [])), "the original deleted: the copy is listed")
            hub["litert-community/D"] = {"d.litertlm": "4"}
            eq(run(), (0, False, []), "a card without a base leaves work")
            tags["litert-community/D"] = "x/D"
            eq((run(), run()), ((1, True, []), (0, True, [])), "and is read once the card names one")
            hub["litert-community/E"], tags["litert-community/E"] = {"e.litertlm": "5"}, "x/E"
            lasting.add("litert-community/E/e.litertlm")
            eq((run(), run()), ((1, True, []), (0, True, [])), "a form that cannot be read settles")
            hub["litert-community/E"] = {"e.litertlm": "6"}
            lasting.clear()
            eq((run(), run()), ((1, True, []), (0, True, [])), "and is read when readable content replaces it")
            transient.add("litert-community/A/a.litertlm")
            hub["litert-community/A"] = {"a.litertlm": "1", "a2.litertlm": "7"}
            eq(run()[1:], (False, []), "a refresh the Hub breaks leaves work")
            transient.clear()
            eq((run(), run()), ((1, True, []), (0, True, [])), "and finishes at the next intake")
            hub["litert-community/A"] = {"a.litertlm": "8", "a2.litertlm": "7"}
            hub["litert-community/E"] = {"e.litertlm": "9"}
            eq((run(), run()), ((2, True, []), (0, True, [])), "two listed files replaced at once")
            hub["mlboydaisuke/F"] = {"f.litertlm": "10"}  # a mirror whose card names no base
            eq(run()[1:], (False, []), "a published file no model takes leaves work")
            tags["mlboydaisuke/F"] = "x/A"
            eq((run(), run()), ((1, True, []), (0, True, [])), "until a card names its base")
        finally:
            mb.hub_pages, ml.add, ml.save, ml.validate = real
            mf.sets_of = sets_of
            ml.coverage = coverage
            ml.read_licence = licence


def conversion_cases() -> None:
    today = "2026-01-01"
    info = {"id": "x/A", "sha": "a" * 40, "createdAt": today, "siblings": []}
    hub = {"models/x/A": info}
    d = {"models": []}
    with patch.object(mb, "hub_json", side_effect=hub.__getitem__), patch.object(mf, "candidates", return_value={}):
        m = ml.add(d, "x/A", ["core"], None, today, known={})
        eq(m["base_revision"], info["sha"], "add takes the revision from the base repo")
        info["sha"] = "b" * 40
        ml.add(d, "x/A", [], None, today, known={})
        eq(m["base_revision"], info["sha"], "add refreshes the base revision")
        del m["base_revision"]
        ml.add(d, "x/A", [], None, today, known={})
        eq(m["base_revision"], info["sha"], "add fills an older entry's base revision")

    def gaps():
        return ml.gaps(d, runtime="litert-lm")

    m["licence"]["read"] = today
    good = {"cpu": {"result": "pass"}}
    bad = {**good, "gpu": {"result": "fail"}}
    g = {"runtime": "llama.cpp", "repo": "x/G", "file": "a.gguf", "set": "w4", "sha256": "1", "answers": {}}
    x = {"runtime": "mlx-swift", "repo": "x/M", "file": "", "set": "w4", "sha256": "2", "answers": good}
    lit = {"runtime": "litert-lm", "repo": "x/L", "file": "a.litertlm", "set": "w4", "sha256": "3", "answers": {}}
    want = {"id": m["id"], "base": m["base"], "base_revision": info["sha"], "set": "w4", "runtime": "litert-lm",
            "against": ml.ref_of(g), "against_checked": True, "why": ["core"]}
    m["files"] = [g]
    eq(gaps(), [{**want, "against_checked": False}], "an unchecked file gives a LiteRT-LM gap, marked unchecked")
    g["answers"] = good
    eq(gaps(), [want], "a passing GGUF gives a LiteRT-LM gap at the same bits")
    m["files"].append(x)
    eq(gaps(), [want], "two passing runtimes give one gap, llama.cpp first")
    m["files"].append({**g, "file": "copy.gguf", "answers": bad})
    eq(gaps(), [{**want, "against": ml.ref_of(x)}], "a failure under another ref leaves MLX")
    x["answers"] = bad
    eq(gaps(), [], "a failure on one backend keeps a file out")
    m["files"] = [{**g, "file": "first.gguf", "sha256": "4", "answers": {}}, g, {**lit, "set": "w8"}]
    eq(gaps(), [want], "pick skips an unchecked GGUF and a LiteRT-LM file at other bits does not count")
    eq([a["base_revision"] for a in ml.gaps(d)], [info["sha"]] * 2, "both default gaps give the base revision")
    del m["base_revision"]
    eq(gaps(), [{**want, "base_revision": None}], "an older entry gives a null base revision")
    eq([a["base_revision"] for a in ml.gaps(d)], [None, None], "default gaps also give null for an older entry")
    m["files"].append(lit)
    eq(gaps(), [], "a listed LiteRT-LM file closes the gap even before its answer check")
    m["files"] = [g]
    for change in ({"retired": {"date": today}}, {"why": ["pipeline"]}, {"licence": {"declared": today}}):
        with patch.dict(m, change):
            eq(gaps(), [], f"no LiteRT-LM gap with {change}")
    d["make_skip"] = {m["base"].upper(): "a person decided"}
    eq(gaps(), [], "make_skip also keeps a model out of LiteRT-LM gaps")


def real_mit_terms() -> str:
    text = (Path(__file__).resolve().parents[1] / "LICENSE").read_text()
    return text[text.index("Permission is hereby granted"):]


def gpu_form_cases(d: dict) -> None:
    """A Mac GPU row takes the pinned engine's GPU form, only when it passed; every other row keeps the plain file."""
    m = copy.deepcopy(next(x for x in d["models"] if x["base"] == "Qwen/Qwen3.5-4B"))
    name = lambda **kw: ml.pick(m, "w8", "litert-lm", **kw)["file"]
    plain, form = "Qwen3.5-4B_int8.litertlm", "Qwen3.5-4B_int8_gpu_composite_v0200.litertlm"
    eq([name(platform="mac"), name(platform="mac", backend="cpu"), name(platform="ios"), name(platform="android"), name()],
       [form, plain, plain, plain, plain], "only a Mac GPU row takes the GPU form")
    next(f for f in m["files"] if f["file"] == form)["answers"]["cpu"]["result"] = "fail"
    eq(name(platform="mac"), plain, "a GPU form that failed its answers falls back to the plain file")
    next(f for f in m["files"] if f["file"] == plain)["answers"]["cpu"]["result"] = "fail"
    eq([ml.pick(m, "w8", "litert-lm", platform=p) for p in ("mac", None)], [None, None], "and never to a v0190 file")
    m = copy.deepcopy(next(x for x in d["models"] if x["base"] == "LiquidAI/LFM2.5-1.2B-Instruct"))
    plain, form = "LFM2.5-1.2B-Instruct_int8.litertlm", "LFM2.5-1.2B-Instruct_int8_v0200.litertlm"
    eq([name(platform="mac"), name(platform="mac", backend="cpu"), name(platform="ios"), name(platform="android"), name()],
       [form, plain, plain, plain, plain], "a _v0200 file is a GPU form of the pinned engine too")
    next(f for f in m["files"] if f["file"] == form)["answers"]["cpu"]["result"] = "fail"
    eq(name(platform="mac"), plain, "a _v0200 file that failed its answers falls back too")
    choose_cases(d)


def choose_cases(d: dict) -> None:
    """A file named by hand runs only on its platform, its set and the GPU, only when it passed, and says why."""
    d = copy.deepcopy(d)
    m = next(x for x in d["models"] if x["base"] == "openbmb/MiniCPM5-2B")
    m.pop("choose", None)
    repo, plain, form, gptq = "litert-community/MiniCPM5-2B/", *(f"MiniCPM5-2B_int4{x}.litertlm" for x in ("", "_v0200", "_gptq_v0200"))
    name = lambda **kw: ml.pick(m, "w4e8", "litert-lm", **kw)["file"]
    eq(name(platform="mac"), form, "the plain recipe before a gptq one")
    m["choose"] = [{"on": "mac", "set": "w4e8", "ref": repo + gptq, "why": "the card names it for this GPU"}]
    eq([name(platform="mac"), name(platform="mac", backend="cpu"), name(platform="ios"), name(platform="android"), name()],
       [gptq, plain, plain, plain, plain], "a chosen file runs on its platform's GPU only")
    eq(ml.pick(m, "w8", "litert-lm", platform="mac")["file"], "MiniCPM5-2B_int8_v0200.litertlm", "and in its set only")
    m["rows_in_sets"] = ["w8"]
    text = "\n".join(ml.platform_rows(d, "mac", False)[0])
    eq(f"{repo}{gptq} is chosen by hand: the card names it for this GPU" in text, True, "the table says why")
    eq("# --- MiniCPM5-2B w8: its rows are in" in text and "# --- MiniCPM5-2B w4e8 ---" in text, True,
       "a hand-written table holds back only the sets it covers")
    mine = lambda: [e for e in ml.check(d) if "choose" in e or "rows_in_sets" in e]
    eq(mine(), [], "a choice with a reason is clean")
    for change, word in (({"why": " "}, "its reason"), ({"set": "w8"}, "not a file of its set"), ({"on": "moon"}, "a platform")):
        old = dict(m["choose"][0])
        m["choose"][0].update(change)
        eq([word in e for e in mine()], [True], f"check stops a choice with {change}")
        m["choose"][0] = old
    m["choose"].append({**m["choose"][0], "ref": repo + form})
    eq(all("two files of one runtime" in e for e in mine()) and bool(mine()), True, "check stops two choices for one arm")
    m["choose"].pop()
    good = m["choose"][0]
    for bad in (None, 5, "x", {}, [None], ["x"], [good, "x"], [good, {k: v for k, v in good.items() if k != "set"}],
                [good, {k: v for k, v in good.items() if k != "on"}], [{**good, "set": ["w4e8"]}], [{**good, "ref": []}],
                [good, good]):
        m["choose"] = bad
        eq(len(mine()), 1, f"check reports a mistyped choose: {str(bad)[:50]}")
    m["choose"] = [good]
    old = next(x for x in d["models"] if x["base"] == "Qwen/Qwen3.5-0.8B")
    f = next(f for f in old["files"] if ml.OLD_GPU_FORM in f["file"])
    old["choose"] = [{"on": "mac", "set": f["set"], "ref": ml.ref_of(f), "why": "x"}]
    eq(["does not load" in e for e in mine()], [True], "check stops a choice of a form the pinned engine does not load")
    old.pop("choose")
    q = copy.deepcopy(next(x for x in d["models"] if x["base"] == "Qwen/Qwen3-0.6B"))
    a, b = ({"runtime": "executorch", "repo": "o/r", "file": x, "set": "w8", "backend": "xnnpack", "recipe": "r", "sha256": x, "bytes": 1,
             "answers": {"cpu": {"result": "pass"}}} for x in ("a.pte", "b.pte"))
    q["files"] += [a, b]
    q["choose"] = [{"on": "mac", "set": "w8", "ref": "o/r/b.pte", "why": "x"}]
    eq([[f["file"] for r, f, _ in ml.extra_arms(q, "w8", p) if r == "executorch"] for p in ("mac", "android")],
       [["b.pte"], ["a.pte"]], "a choice reaches the optional runtimes, on its platform only")
    m["rows_in_sets"] = ["w9"]
    eq(len(mine()), 1, "check stops an unknown set in rows_in_sets")
    next(f for f in m["files"] if f["file"] == gptq)["answers"]["cpu"]["result"] = "fail"
    eq(name(platform="mac"), form, "a chosen file that failed its answers is not run")


def extra_runtime_cases(d: dict, root: Path) -> None:
    """Use a real checked set, a small Hub and the usual answer-record loader and cell validator."""
    m = copy.deepcopy(next(x for x in d["models"] if x["base"] == "Qwen/Qwen3-0.6B"))
    d = {**d, "models": [m]}
    lit, gguf_file, mlx_file = [ml.pick(m, "w8", r) for r in mf.RUNTIMES]
    known = json.loads(mf.BITS_FILE.read_text())
    shape = known[gguf_file["sha256"]]
    et = "mlboydaisuke/Qwen3-0.6B-ExecuTorch-w8"
    core = "mlboydaisuke/Qwen3-0.6B-CoreAI-w8"
    stem = "Qwen3-0.6B-ET1.5.1-xnnpack-8da8w-g32-emb8-ctx2048"
    pte, folder = stem + ".pte", "Qwen3-0.6B-CoreAI-macOS-w8-ctx2048"
    revision = "a" * 40
    et_sha = hashlib.sha256(b"pte").hexdigest()
    recipe = {"pte_sha256": et_sha, "executorch": "1.5.1",
              "export_args": {"quantization.qmode": "8da8w", "quantization.group_size": 32}}
    bundle = {"metadata.json": b"{}", "main.aimodel/main.mlirb": b"asset", "tokenizer/metadata.json": b"tok"}
    blobs = {et: {pte: b"pte", stem + ".recipe.json": json.dumps(recipe).encode()},
             core: {**{folder + "/" + n: v for n, v in bundle.items()}, "README.md": b"outside"}}
    hub = {repo: {n: {"size": len(v), "sha256": None if n.endswith(".json") else hashlib.sha256(v).hexdigest()}
                  for n, v in files.items()} for repo, files in blobs.items()}
    hub[mf.MADE_REPO] = {}
    for f in (lit, gguf_file):
        hub[f["repo"]] = {f["file"]: {"size": f["bytes"], "sha256": f["sha256"]}}
    local = root / folder
    for n, v in bundle.items():
        (local / n).parent.mkdir(parents=True, exist_ok=True)
        (local / n).write_bytes(v)
    core_sha = ac.content_key(local, "core-ai")
    eq(core_sha, mb.content_key({n: hashlib.sha256(v).hexdigest() for n, v in bundle.items()}),
       "Core AI keys include every bundle-relative path, even repeated basenames")
    with_config = root / "with-config" / folder
    for n, v in {**bundle, "config.json": b"{}"}.items():
        (with_config / n).parent.mkdir(parents=True, exist_ok=True)
        (with_config / n).write_bytes(v)
    eq(ac.content_key(with_config, "core-ai"), mb.content_key({n: hashlib.sha256(v).hexdigest()
                                                    for n, v in {**bundle, "config.json": b"{}"}.items()}),
       "a Core AI bundle with a config.json is still keyed by every file, as on the Hub")
    eq(mf.own_name("executorch", "Qwen3-0.6B-ExecuTorch", m["base"]), False, "a Hub id without an owner is no file")
    generic = [{"runtime": "executorch", "repo": f"someone{i}/Qwen3-0.6B-ExecuTorch", "file": "model.pte"} for i in (1, 2)]
    ids = [ml.catalog_id(f, {}) for f in generic]
    eq(len(set(ids)), 2, "two repos' model.pte files get two ids")
    by_set = [{"runtime": "executorch", "repo": f"{mf.MADE_MLX_OWNER}/Qwen3-0.6B-ExecuTorch-{s}",
               "file": "Qwen3-0.6B-ctx2048.pte"} for s in ("w4", "w8")]
    eq(len({ml.catalog_id(f, {}) for f in by_set}), 2, "one file name in two sets' repos gets two ids")
    in_folders = [{"runtime": "executorch", "repo": "someone/Qwen3-0.6B-ExecuTorch", "file": f"{s}/model.pte"}
                  for s in ("w4", "w8")]
    eq(len({ml.catalog_id(f, {}) for f in in_folders}), 2, "one file name in two folders of a repo gets two ids")
    plain = {"runtime": "executorch", "repo": "someone/Qwen3-0.6B-ExecuTorch",
             "file": "Qwen3-0.6B-ET1.5.1-xnnpack-default-ctx2048.pte"}
    eq(ml.catalog_id(plain, {}).startswith("own-export/someone-"), True, "a recipe name without bits gets the repo id")
    eq(ac.content_key(with_config, "mlx-swift") != ac.content_key(with_config, "core-ai"), True,
       "only the core-ai runtime keys a folder as a Core AI bundle")

    def open_hub(url):
        repo, name = url.removeprefix(mb.HUB + "/").split(f"/resolve/{revision}/")
        return io.BytesIO(blobs[repo][name])

    def read_coreai(path):
        eq(ac.content_key(Path(path), "core-ai"), core_sha, "the source reader sees exactly the bundle at the pinned revision")
        return {**shape, "format": "coreai"}

    read = mf.read_candidate

    def read_candidate(repo, name, cache):
        if repo == mlx_file["repo"]:
            return dict(mlx_file)
        return read(repo, name, cache)

    def search(author, text, base=""):
        return {mf.MADE_MLX_OWNER: [et, core, et.replace("0.6B", "0.6B-Base")],
                "Qwen": [mlx_file["repo"], gguf_file["repo"]], "": [et]}.get(author, [])

    today = "2026-12-21"
    checks = root / "results" / "answer-check" / today
    checks.mkdir(parents=True)

    def record(runtime, ref, sha, fail=False):
        answers = [{"question": q, "text": t, "hit_the_limit": False}
                   for (q, _), t in zip(ac.QUESTIONS, ("Paris", "42", "Tuesday", "H₂O"))]
        if fail:
            answers[0]["text"] = "London"  # a claimed pass must be judged again
        (checks / (runtime + ".json")).write_text(json.dumps(
            dict(runtime=runtime, ref=ref, sha256=sha, backend="cpu", date=today, on="Linux",
                 answers=answers, result="pass")))
        ml.records.cache_clear()

    for f in (lit, gguf_file, mlx_file):
        record(f["runtime"], ml.ref_of(f), f["sha256"])
    record("executorch", "local/" + pte, et_sha)
    record("core-ai", folder, core_sha)

    def refresh():
        ml.add(d, m["base"], [], None, today, quiet=True, known=known)
        eq(ml.validate(d, known), [], "freshly tracked files, sets, bits and answer records agree")
        return [f["runtime"] for f in m["files"] if f["runtime"] in mf.EXTRA_RUNTIMES]

    def extras(text):
        return [line.split()[1] for line in text.splitlines() if line.startswith(("mac ", "android ", "ios "))
                and line.split()[1] in mf.EXTRA_RUNTIMES]

    with patch.object(ml, "ROOT", root), patch.object(ml, "read_licence", return_value=m["licence"]), \
            patch.object(mf, "repos_of", return_value=[lit["repo"]]), patch.object(mf, "search", side_effect=search), \
            patch.object(mf, "read_candidate", side_effect=read_candidate), \
            patch.object(mb, "hub_json", return_value={"id": m["base"], "sha": revision}), \
            patch.object(mb, "hub_files", side_effect=lambda repo, rev="main": (revision, hub[repo])), \
            patch.object(mb, "open_hub", side_effect=open_hub), patch.object(mb, "read_coreai", side_effect=read_coreai), \
            patch.object(mb, "read_pte", return_value={**shape, "format": "pte", "backend": "XnnpackBackend"}):
        eq(refresh(), list(mf.EXTRA_RUNTIMES), "both extras join the checked w8 set")
        eq(m["sets"]["w8"]["core-ai"], [core + "/" + folder], "the Core AI ref names the Hub folder")
        files = ml.export(d)[0]["files"]
        eq(list(files), list(mf.RUNTIMES + mf.EXTRA_RUNTIMES), "export includes the checked optional files")
        eq((files["executorch"]["file"], files["executorch"]["sha256"], files["core-ai"]["sha256"]),
           (pte, et_sha, core_sha), "the recipe is separate from the PTE hash and the bundle has its own hash")
        expected = {"mac": ["executorch", "core-ai"], "ios": ["core-ai"], "android": ["executorch"]}
        for weekly in (True, False):
            m["weekly_round"] = weekly
            for p in ml.PLATFORMS:
                text = ml.table(d, p, weekly)
                eq(extras(text), expected[p], f"{p} runs only supported extras (weekly={weekly})")
                eq(extras(ml.table(d, p, not weekly)), [], "no duplicate in the other round")
                path = root / f"{p}.cells"
                path.write_text(text)
                eq(vc.validate_file(path, require_anchor=True)[0], [], f"valid {p} cells including extra arms")
                if p != "ios":
                    eq(all(x in text for x in ("own-export/" + stem, "file=" + pte, "backend=xnnpack",
                                               "recipe=et1.5.1-xnnpack-8da8w-g32-emb8")), True, "ExecuTorch arm and recipe")
                if p != "android":
                    eq("core-ai core-ai/qwen3-0.6b-gpu" in text, True, "the own-export Core AI arm")
            rungs = ml.k_rungs(d)
            eq(extras("".join(rungs.values())), expected["mac"] if weekly else [], "only weekly Mac rows enter rungs")
        m["weekly_round"] = True
        cat = json.loads(ml.catalog(d, known))
        eq(cat["core-ai"][0]["hfFilePatterns"], [folder + "/**"], "catalog includes the whole bundle")
        eq(cat["executorch"][0]["hfFilePatterns"], [pte, stem + ".recipe.json"], "catalog includes the sidecar")
        et_file = ml.pick(m, "w8", "executorch")
        with patch.dict(et_file, backend="mlx"):
            eq(extras(ml.table(d, "android", True)), [], "no Apple delegate on Android")
        with patch.dict(et_file, bytes=100_000_000_000):
            eq([f["runtime"] for f in ml.platform_rows(d, "mac")[1]].count("mlx-swift"), 2,
               "an oversized extra cannot suppress required rows")
        record("executorch", et + "/" + pte, et_sha, fail=True)
        eq(refresh(), ["core-ai"], "a wrong answer keeps just that extra out of the tracked set")
        eq(extras(ml.table(d, "mac", True)), ["core-ai"], "the other extra still runs")
        eq(set(ml.export(d)[0]["files"]), {*mf.RUNTIMES, "core-ai"}, "a failed extra leaves the set exportable")
        record("executorch", et + "/" + pte, et_sha)
        record("mlx-swift", ml.ref_of(mlx_file), mlx_file["sha256"], fail=True)
        eq(refresh(), [], "a failing required runtime keeps both extras out")
        record("mlx-swift", ml.ref_of(mlx_file), mlx_file["sha256"])
        hub[lit["repo"]] = {}
        eq(refresh(), [], "two passing extras cannot complete a set missing LiteRT-LM")
        eq((ml.export(d), ml.k_rungs(d), [extras(ml.table(d, p, True)) for p in ml.PLATFORMS]),
           ([], {}, [[], [], []]), "no export, rungs or extra rows for an incomplete set")


def cut_cases(d: dict) -> None:
    """The Android table in parts by the size of their files."""
    outputs = ml.android_cuts(d)
    whole = [x for x in ml.table(d, "android", True).splitlines() if x.startswith("android ") and x != ml.ANDROID_ANCHOR]
    parts = [[x for x in text.splitlines() if x.startswith("android ")] for text in outputs.values()]
    eq([x for rows in parts for x in rows[1:]], whole, "the parts hold the Android table's rows once each, in its order")
    eq({rows[0] for rows in parts}, {ml.ANDROID_ANCHOR}, "every part starts with the session anchor")
    eq([p.name for p in outputs], [f"dashboard-tracked-v1-android-{n}.cells" for n in range(1, len(parts) + 1)], "their names")
    sets = [re.findall(r"^# --- (.*) ---$", text, re.M) for text in outputs.values()]
    eq(len(sum(sets, [])), len(set(sum(sets, []))), "no set is in two parts")
    sizes = {**{ml.ref_of(f): f["bytes"] for m in d["models"] for f in m["files"]},
             **{x["ref"]: x["bytes"] for m in d["models"] for x in m.get("follow", []) if x.get("bytes")},
             "unsloth/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_K_M.gguf": ml.ANCHOR_BYTES}
    room = {k: v["part_gb"] for k, v in d["devices"].items() if v.get("part_gb")}
    eq(sorted(room), ["pixel8a", "s26"], "the phones that cannot hold the whole table")
    eq([k for rows in parts for k, gb in room.items() if ml.row_gb(rows, sizes, k) > gb], [], "each part fits every one of them")
    eq(all(ml.row_gb(parts[0], sizes, k) < ml.row_gb(whole, sizes, k) for k in room), True, "and the whole table is larger")
    pair = ["android litert-lm r/a short-chat backend=cpu file=f", "android litert-lm r/a long backend=gpu file=f",
            "android llama.cpp r/b short-chat file=g exclude-on=p:too-large"]
    eq((round(ml.row_gb(pair, {"r/a/f": 2e9, "r/b/g": 5e9}, "p"), 3), round(ml.row_gb(pair, {"r/a/f": 2e9, "r/b/g": 5e9}, "q"), 3)),
       (4.0, 9.0), "a file counts once, once more for a CPU weight cache, and not where the phone leaves the row out")
    small = copy.deepcopy(d)
    small["devices"]["pixel8a"]["part_gb"] = 2
    raises("a set larger than a part stops the write", lambda: ml.android_cuts(small), "over the phone's part_gb")
    unsized = copy.deepcopy(d)
    for x in [x for m in unsized["models"] for x in m.get("follow", [])]:
        x.pop("bytes", None)
    raises("a file with no size stops the write", lambda: ml.android_cuts(unsized), "no size in the list")
    free = copy.deepcopy(d)
    for v in free["devices"].values():
        v.pop("part_gb", None)
    eq(ml.android_cuts(free), {}, "no part_gb, no parts")
    wrong = copy.deepcopy(d)
    wrong["devices"]["m4max"]["part_gb"], wrong["devices"]["s26"]["part_gb"] = 10, "25"
    eq([e for e in ml.validate(wrong) if "part_gb" in e], ["device m4max: part_gb is a positive number, of an Android phone",
                                                          "device s26: part_gb is a positive number, of an Android phone"],
       "part_gb is checked")
    names = [p.relative_to(ml.ROOT).as_posix() for p in outputs]
    with tempfile.TemporaryDirectory() as t:
        schedule = Path(t) / "schedule.json"
        got = []
        for cells in (names, ["matrices/dashboard-tracked-v1-android.cells"], names[1:],
                      [*names, "matrices/dashboard-tracked-v1-android.cells"], [*names, names[0].replace("-1.", "-99.")]):
            schedule.write_text(json.dumps({"devices": {"s26": {"extra_cells": [{"cells": c} for c in cells]}, "x": {}}}))
            with patch.object(ml, "SCHEDULE", schedule):
                got.append(len(ml.cuts_unscheduled(list(outputs))))
        eq(got, [0, 0, 1, 1, 1], "a phone runs all parts, or the whole table, never some of them or both")


def rung_cases(d: dict) -> None:
    rows = [f"mac litert-lm model-{i} long-context-1024-gen256 runs=4 cooldown=60" for i in range(3)]
    eq(ml.k_rung_groups({"params_b": 12, "mac_row_minutes": 12}, rows),
       [(rows[:2], 1800), (rows[2:], 1020)], "two rows fit exactly at the budget, the next starts a rung")
    varied = ["mac litert-lm model long-context-1024-gen256 runs=2",
              "mac litert-lm model native-benchmark-1024x256 runs=4 cooldown=300"]
    eq(ml.k_rung_groups({"params_b": 2, "mac_row_minutes": 2}, varied),
       [(varied, 750)], "row estimates scale with runs and include default and explicit cooldowns")
    eq(ml.k_rung_groups({"params_b": 9}, rows), [(rows[:2], 1440), (rows[2:], 840)],
       "unmeasured small models still obey the budget")
    for params in (10, 27, None):
        eq(ml.k_rung_groups({"params_b": params}, rows), [([row], None) for row in rows],
           f"unmeasured model of {params}B gets one row per rung")
    eq(ml.k_rung_groups({"params_b": 27, "mac_row_minutes": 30}, rows),
       [([row], 2100) for row in rows], "an indivisible over-budget row gets a rung of its own")

    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        rung_dir = root / "matrices" / "rungs"
        rung_dir.mkdir(parents=True)
        schedule = root / "schedule.json"
        tracked = root / "tracked-models.json"
        catalog = root / "extra-catalog.json"
        bits = root / "file-bits.json"
        known = json.loads(mf.BITS_FILE.read_text())
        bits.write_text("original bits\n")
        tracked.write_text("original list\n")
        catalog.write_text("original catalog\n")
        old_list = '[ "matrices/rungs/m4max-k-old.cells" ]'
        source = ('{\r\n  "devices" : {"m4max" : {"parts": [\r\n'
                  '    {"tag":"b", "rungs": [ "other.cells" ]},\r\n'
                  '    {"rungs" : ' + old_list + ', "tag" : "k", "hours": 1.00}]},\r\n'
                  '  "iphone18pro": {"parts": [{"tag":"k", "rungs": ' + old_list + '}]}}}\r\n')
        schedule.write_bytes(source.encode())
        stale = rung_dir / "m4max-k-old.cells"
        stale.write_text(ml.RUNG_MARK + "\nold\n")
        old_large = rung_dir / "m4max-k-qwen3.8-27b.cells"
        old_large.write_text(ml.RUNG_MARK + "\nold unsplit rung\n")
        manual = rung_dir / "m4max-k-manual.cells"
        manual.write_text("# manual rung\n")
        old_part, own_part = (root / "matrices" / f"dashboard-tracked-v1-android-{n}.cells" for n in (98, 99))
        old_part.write_text(ml.RUNG_MARK + "\nold part\n")
        own_part.write_text("# written by hand\n")

        def snapshot():
            return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

        # Keep the split fixture independent of subsequent updates to the measured estimate.
        d = copy.deepcopy(d)
        next(m for m in d["models"] if m["id"] == "qwen3.8-27b")["mac_row_minutes"] = 18
        with patch.multiple(ml, ROOT=root, LIST=tracked, CATALOG=catalog, SCHEDULE=schedule), \
                patch.object(mf, "BITS_FILE", bits):
            outputs = ml.k_rungs(d)
            paths = list(outputs)
            by_model = {}
            ml.platform_rows(d, "mac", True, by_model)
            expected_rows = [row for lines in by_model.values() for row in lines if row.startswith("mac ")]
            eq([row for content in outputs.values() for row in content.splitlines()
                if row.startswith("mac ") and row != ml.MAC_ANCHOR], expected_rows,
               "rungs cover all generated Mac payload rows in table order")
            eq(all(next(row for row in content.splitlines() if row.startswith("mac ")) == ml.MAC_ANCHOR
                   for content in outputs.values()), True, "every rung starts with the session anchor")
            large_paths = [p for p in paths if p.name.startswith("m4max-k-qwen3.8-27b-")]
            large_rows = [row for row in by_model["qwen3.8-27b"] if row.startswith("mac ")]
            eq([p.name for p in large_paths],
               [f"m4max-k-qwen3.8-27b-{i}.cells" for i in range(1, len(large_rows) + 1)],
               "the measured large model splits into stably numbered rungs")
            eq(all("expected sitting 23 min" in outputs[p] for p in large_paths), True,
               "each large-model rung includes its cooldown and sitting allowance")
            eq(all(len(group) == 1 or (seconds is not None and seconds <= ml.K_RUNG_BUDGET_SECONDS)
                   for m in d["models"] for group, seconds in ml.k_rung_groups(
                       m, [row for row in by_model.get(m["id"], []) if row.startswith("mac ")])), True,
               "every multi-row rung has an estimate within the budget")
            collision = large_paths[0]
            collision.write_text("# hand-written collision\n")
            before = snapshot()
            raises("an unmarked filename collision stops the write", lambda: ml.write(copy.deepcopy(d), known),
                   "not marked as generated")
            eq(snapshot(), before, "the unmarked collision leaves all files byte-identical")
            collision.unlink()

            bad = copy.deepcopy(d)
            runnable = [m for m in bad["models"] if ml.k_rungs({**bad, "models": [m]})]
            runnable[0]["id"], runnable[1]["id"] = "slug_clash", "slug-clash"
            before = snapshot()
            raises("a slug collision stops the write", lambda: ml.write(bad, known), "slug collision")
            eq(snapshot(), before, "slug collisions are detected before saving the list, bits, or outputs")

            bad = copy.deepcopy(d)
            large = next(m for m in bad["models"] if m["id"] == "qwen3.8-27b")
            small = next(m for m in bad["models"] if m["id"] == "qwen3-0.6b")
            large["id"], small["id"] = "split", "split-1"
            before = snapshot()
            raises("a numbered rung colliding with another model's slug stops the write",
                   lambda: ml.write(bad, known), "filename collision")
            eq(snapshot(), before, "numbered filename collisions leave all files byte-identical")

            ml.write(copy.deepcopy(d), known)
            eq(stale.exists(), False, "a stale marked rung is removed")
            eq(old_large.exists(), False, "the marked unsplit rung is removed after splitting")
            eq(manual.read_bytes(), b"# manual rung\n", "a stale unmarked rung survives")
            eq((old_part.exists(), own_part.exists()), (False, True), "a part the list no longer makes goes, a file made by hand stays")
            eq(all(p.read_text() == outputs[p] and ml.marked_rung(p) for p in paths), True,
               "each generated rung contains its ownership marker")
            new_list = json.dumps([p.relative_to(root).as_posix() for p in paths])
            eq(schedule.read_bytes(), source.replace(old_list, new_list, 1).encode(),
               "only Mac part k's list bytes change, including with CRLF and another part k")
            before = snapshot()
            with patch.object(mf, "write_text", wraps=mf.write_text) as writer:
                ml.write(copy.deepcopy(d), known)
                eq(writer.call_count, 0, "a repeated write replaces no unchanged files")
            eq(snapshot(), before, "a repeated write is byte-identical")

            # The original repository may have no rungs member yet.
            no_rungs = source.replace('"rungs" : ' + old_list + ', ', '', 1)
            schedule.write_bytes(no_rungs.encode())
            changed = ml.schedule_with_rungs(paths)
            expected = json.loads(no_rungs)
            expected["devices"]["m4max"]["parts"][1]["rungs"] = json.loads(new_list)
            eq(json.loads(changed), expected, "a missing rungs list is inserted only in Mac part k")
            eq(changed.replace(', "rungs": ' + new_list, '', 1), no_rungs,
               "inserting a rungs member preserves every previous byte")

    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        schedule = root / "schedule.json"
        part = root / "part.cells"
        rung = root / "rung.cells"
        schedule.write_text(json.dumps({"devices": {"m4max": {"platform": "mac", "parts": [
            {"tag": "k", "cells": part.name, "rungs": [rung.name]}]}}}))
        running = ["mac llama.cpp model short-chat",
                   "mac mlx-swift model short-chat exclude-on=another-mac:reason",
                   "mac mlx-swift model2 short-chat exclude-on=other,m4max:reason",
                   "mac executorch model short-chat backend=mlx",
                   "mac executorch model short-chat backend=mlx beside=v1.6.0",
                   "mac executorch model short-chat backend=mlx beside=v1.7.0"]
        skipped = ["mac llama.cpp excluded short-chat exclude=reason",
                   "mac llama.cpp manual short-chat manual=1",
                   "mac llama.cpp model short-chat beside=b13368",
                   "mac litert-lm model short-chat beside=v0.21.0"]
        part.write_text("\n".join([ml.MAC_ANCHOR, *running, *skipped]) + "\n")
        for row in skipped:
            rung.write_text("\n".join([*running, row, ml.MAC_ANCHOR]) + "\n")
            eq(vc.check_rungs(["k"], schedule, root), [], f"skipped row may be in a rung: {row}")
        rung.write_text("\n".join(running) + "\n")
        eq(vc.check_rungs(["k"], schedule, root), [], "all skipped rows and anchors may be omitted")
        for row in running:
            rung.write_text("\n".join(r for r in running if r != row) + "\n")
            errors = vc.check_rungs(["k"], schedule, root)
            eq(len(errors) == 1 and "missing" in errors[0], True, f"missing runnable row fails: {row}")
        rung.write_text("\n".join([*running, running[-1]]) + "\n")
        eq(any("extra" in e for e in vc.check_rungs(["k"], schedule, root)), True,
           "a runnable beside row counted twice fails")


def main() -> int:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        q4, q6, q8, f32 = 2, 14, 8, 0
        gguf(tmp / "pure.gguf", [("token_embd.weight", [512, 1024], q4), ("blk.0.ffn_up.weight", [512, 2048], q4),
                                 ("blk.0.attn_norm.weight", [512], f32)])
        gguf(tmp / "named-Q4_0.gguf", [("token_embd.weight", [512, 1024], q6), ("blk.0.ffn_up.weight", [512, 2048], q4)])
        gguf(tmp / "q8.gguf", [("token_embd.weight", [512, 1024], q8), ("output.weight", [512, 1024], q8),
                               ("blk.0.ffn_up.weight", [512, 2048], q8)])
        mlx(tmp / "m4", 4, 64, {})
        mlx(tmp / "m4mixed", 4, 64, {"model.layers.0.mlp.up_proj": 8})
        mlx(tmp / "m4e8", 4, 64, {"model.embed_tokens": 8})
        mlx(tmp / "mlies", 4, 64, {}, config_bits=8)
        pure, named, full8, m4, mixed = (mb.read_model(str(tmp / n)) for n in
                                         ("pure.gguf", "named-Q4_0.gguf", "q8.gguf", "m4", "m4mixed"))
        eq((pure["bpw"], pure["tied_head"]), (4.5, True), "GGUF Q4_0: 4.5 bits with scales, tied head")
        eq(full8["groups"]["head"]["bpw"], 8.5, "GGUF Q8_0 output tensor is the head")
        eq(m4["bpw"], 4.5, "MLX 4-bit group 64: 4.5 bits with scales and biases")
        eq(m4["groups"]["body"]["weights"], 2048 * 512, "a vision tensor is not counted")
        eq([mf.set_of(x) for x in (pure, named, full8, m4, mixed)], ["w4", None, "w8", "w4", None],
           "the set comes from the stored bits, not from the file name or the config's one number")
        eq(mf.set_of(mb.read_model(str(tmp / "m4e8"))), "w4h8", "a tied 8-bit table over a 4-bit body is w4h8")
        eq(mb.differences(pure, m4), [], "pure Q4_0 and MLX 4-bit are the same bits")
        eq(mb.differences(named, m4), ["head 6 vs 4", "embedding 6 vs 4"], "a Q4_0 file with a 6-bit embedding is not")
        raises("a config that disagrees with the tensors stops the read", lambda: mb.read_model(str(tmp / "mlies")),
               "bits stored")
        (tmp / "m4e8" / mb.MLX_INDEX).write_text(json.dumps({"weight_map": {"lm_head.weight": "x"}}))
        raises("a tensor the index names and no shard holds stops the read", lambda: mb.read_model(str(tmp / "m4e8")), "index")
        gguf(tmp / "bodyonly.gguf", [("blk.0.ffn_up.weight", [512, 2048], q4)])
        eq(mf.set_of(mb.read_model(str(tmp / "bodyonly.gguf"))), None, "a file without a token embedding is in no set")
        drafter = [("token_embd.weight", [512, 1024], q8), ("blk.0.ffn_up.weight", [512, 2048], q8),
                   ("blk.1.ffn_up.weight", [512, 2048], 1), ("blk.1.nextn.eh_proj.weight", [512, 2048], 1)]
        gguf(tmp / "nextn.gguf", drafter, {"toy.block_count": 2, "toy.nextn_predict_layers": 1})
        eq(mf.set_of(mb.read_model(str(tmp / "nextn.gguf"))), "w8", "a next-token drafter's block is not the decoder")
        blocks = [(f"blk.{i}.attn_{x}.weight", [512, 1024], q8) for i in range(3) for x in ("k", "v", "q")]
        gguf(tmp / "sharedkv.gguf", [("token_embd.weight", [512, 1024], q8), *blocks],
             {"gemma4.block_count": 3, "gemma4.attention.shared_kv_layers": 2}, "gemma4")
        eq(mb.read_model(str(tmp / "sharedkv.gguf"))["groups"]["body"]["weights"], 5 * 512 * 1024,
           "keys and values of blocks that reuse an earlier block's are not counted; their queries are")
        gguf(tmp / "sharedtoy.gguf", [("token_embd.weight", [512, 1024], q8), *blocks],
             {"toy.block_count": 3, "toy.attention.shared_kv_layers": 2})
        eq(mb.read_model(str(tmp / "sharedtoy.gguf"))["groups"]["body"]["weights"], 9 * 512 * 1024,
           "another architecture's are counted as they stand")
        for what, numbers in (("no block count", {}), ("as many shared layers as blocks", {"gemma4.block_count": 3}),
                              ("a count that is no whole number", {"gemma4.block_count": 9.5})):
            gguf(tmp / "sharedbad.gguf", [("token_embd.weight", [512, 1024], q8), *blocks],
                 {**numbers, "gemma4.attention.shared_kv_layers": 3}, "gemma4")
            try:
                got = mb.read_model(str(tmp / "sharedbad.gguf"))["groups"]
            except ValueError as e:
                got = "not read" in str(e)
            eq(got, True, f"shared key and value layers with {what} stop the reading")
        gguf(tmp / "sharedhalf.gguf", [("token_embd.weight", [512, 1024], q8), *blocks],
             {"gemma4.block_count": 3, "gemma4.attention.shared_kv_layers": 1.5}, "gemma4")
        try:
            got = mb.read_model(str(tmp / "sharedhalf.gguf"))["groups"]
        except ValueError as e:
            got = "not read" in str(e)
        eq(got, True, "one and a half shared layers stop the reading")
        eq([mb.mlx_group("model.layers.3.ple." + x) for x in ("ple_embedding.ngram_embedding.7", "key_proj", "value_proj")],
           ["ple", "body", "body"], "Qwen4's n-gram tables are per-layer tables; the projections beside them are not")
        before = ac.content_key(tmp / "m4")
        (tmp / "m4" / "chat_template.jinja").write_text("x")
        eq(ac.content_key(tmp / "m4") != before, True, "an MLX folder's content covers its template")
    litertlm_cases()
    tally = mb.Tally()
    tally.add("body", 97996, 4, 0, "")
    tally.add("body", 2004, 8, 0, "")
    eq(tally.result("x")["groups"]["body"]["width"], "mixed", "97.996% is not 98%")
    two = ["m-00001-of-00002.gguf", "m-00002-of-00002.gguf"]
    eq(mb.shard_names(two[0], [*two, "n-00001-of-00002.gguf", "m-draft-00001-of-00002.gguf"]), two, "the shards of a split GGUF")
    raises("a missing MLX shard stops the read", lambda: mb.mlx_shards(["config.json", "m-00001-of-00002.safetensors"]), "missing")
    raises("a missing shard stops the read", lambda: mb.shard_names(two[0], two[:1]), "missing")

    base = "Qwen/Qwen3.5-2B"
    eq([mf.same_model(r, base, r"[-_]gguf$") for r in
        ("unsloth/Qwen3.5-2B-GGUF", "bartowski/Qwen_Qwen3.5-2B-GGUF", "turintech/Qwen3.5-2B-Artemis-GGUF",
         "unsloth/Qwen3.5-2B-MTP-GGUF")], [True, True, False, False], "a derivative's repo is not the model's")
    eq(mf.same_model("x/Model-15B-GGUF", "y/Model-1.5B", r"[-_]gguf$"), False, "15B is not 1.5B")
    eq([mf.same_model(r, "acme/ACME-Model-4B-BF16", r"[-_]gguf$") for r in
        ("x/Model-4B-GGUF", "x/ACME-Model-4B-GGUF", "x/acme_Model-4B-GGUF", "x/Model-4B-FP8-GGUF", "x/Model-4B-Base-GGUF")],
       [True, True, True, False, False], "a publisher's name in front and -BF16 name no other model")
    hub, mb.hub_json = mb.hub_json, lambda path: [
        {"id": "x/Model-4B-GGUF", "tags": ["base_model:acme/ACME-Model-4B-BF16", "base_model:quantized:acme/ACME-Model-4B-BF16"]},
        {"id": "y/Model-4B-GGUF", "tags": ["base_model:other/Model-4B"]}, {"id": "z/Model-4B-GGUF", "tags": []}]
    try:
        eq([mf.search("", "Model-4B", "acme/ACME-Model-4B-BF16", declared=d) for d in (True, False)],
           [["x/Model-4B-GGUF"], ["x/Model-4B-GGUF", "z/Model-4B-GGUF"]], "a shortened name needs a card that names the base")
    finally:
        mb.hub_json = hub
    eq(mf.same_model("x/Model-4B-GGUF", "acme/Model-4B-FP8", r"[-_]gguf$"), False, "an FP8 source keeps its name")
    eq([bool(mf.TARGETED.search(x)) for x in ("M_input2048.litertlm", "M_npu.litertlm", "M_Google_Tensor_G6.litertlm",
                                              "M.qualcomm.sm8850.litertlm", "draft.litertlm")],
       [False, True, True, True, True], "files for one chip and drafters are left out, by whole words")

    def shape(**groups):
        return {"groups": {g: {"weights": n, "width": "4"} for g, n in groups.items()}}

    files = [{"runtime": r, "sha256": r} for r in mf.RUNTIMES]
    known = {"llama.cpp": shape(body=100, embedding=20, ple=50), "mlx-swift": shape(body=101, embedding=20, ple=50),
             "litert-lm": shape(body=100, embedding=20)}
    eq([len(v) for v in mf.agreed(files, known)["w4"].values()], [0, 1, 1], "a file that lacks a table is not in the set")
    files = [{"runtime": "llama.cpp", "sha256": "odd"}, *files]
    known.update({"odd": shape(body=90, embedding=20), "litert-lm": shape(body=100, embedding=20, ple=50)})
    for order in (files, files[::-1]):
        eq({f["sha256"] for v in mf.agreed(order, known)["w4"].values() for f in v}, set(mf.RUNTIMES),
           "the order files are found in does not change a set")

    eq([ac.judge(x, ac.QUESTIONS[0][1]) for x in ("Paris.", "<think>x</think>Paris", "Paris</think> London", "<think>Paris")],
       [True, True, False, False], "only the text after the thought is the answer")
    eq([ac.judge(x, ac.QUESTIONS[1][1]) for x in ("12 + 30 = 42, so 42.</ifm|think>42", "So 42.</ifm|think>",
                                                  "<ifm|think>42")],
       [True, False, False], "a model's own form of the thought tags (</ifm|think>) ends the thought too")
    eq([ac.judge(x, ac.QUESTIONS[1][1]) for x in ("42.", "**42**", "-42", "42.5", "142", "42,000", "42/7", "- 42", "42 / 7", "42e+3", "42 + 1", "42%", "12 + 30 = 42.",
                                                      "12 + 30 = 42  Answer: 42", "12 + 30 = 42\n\n42", "\\boxed{42}")],
       [True, True, False, False, False, False, False, False, False, False, False, False, True, True, True, True],
       "the number is read whole")
    eq([ac.judge(x, ac.QUESTIONS[3][1]) for x in ("H2O", "H₂O.", "$\\text{H}_2\\text{O}$", "$\\mathrm{H_2O}$",
                                                      "$\\mathrm{H_{2}O}$", "$H_2O$.", "H2O2", "HO", "CO2", "D2O",
                                                      "$\\text{H}_2\\text{O}_2$", "$H_2O _2$", "Water is CO2, not $H_2O$.",
                                                      "$H_{2O}$", "$H_2*O$", "\\(\\mathrm{H_2O}\\)", "$\\boxed{\\mathrm{H_2O}}$",
                                                      "$$H_2O$$", "\\[\\text{H}_2\\text{O}\\]",
                                                      "$H__{2}O$", "$H_{_{2}}O$", "$H_{ 2 }O$", "$\\boxed{\\boxed{H_2O}}$",
                                                      "$\\ boxed{H_2O}$", "$ \\boxed{ H_2O } $")],
       [True, True, True, True, True, True, False, False, False, False, False, False, False,
        False, False, True, True, True, True, False, False, True, False, False, True],
       "a formula written in LaTeX counts only when the whole answer is the formula")
    eq([ac.judge(x, ac.QUESTIONS[i][1]) for i, x in ((0, "Lyon, not _Paris_."), (2, "Wednesday, not _Tuesday_."),
                                                      (0, "$\\text{Paris}$"))],
       [False, False, True], "the other word answers are judged as before")
    said = ("Paris", "42", "Tuesday", "H₂O")
    def four(before, after):
        return [{"question": q, "text": before + t + after, "hit_the_limit": False} for (q, _), t in zip(ac.QUESTIONS, said)]
    eq([ac.verdict({"runtime": "litert-lm", "result": "fail", "answers": four(*x)}) for x in
        (("<|message_model|><|content_text|>", "<|end_message|>"), ("<|im_start|>", "<|im_end|>"), ("", ""),
         ("<|message_model|><|content_thinking|>", "<|end_message|>"))],
       ["pass", "fail", "pass", "fail"], "the message marks a card tells an app to remove do not spoil an answer; other marks do")
    eq(ac.judge("4<|end_message|>2", "42"), False, "a mark between two digits does not join them")
    eq([ac.unmarked(x) != x for x in ("<|content_text|>42<|end_message|>", "<|content_thinking|>42<|end_message|>", " 42 ")],
       [True, False, False], "a record says marks_removed only when they were")
    eq([ac.verdict({"runtime": rt, "error": e, "answers": a}) for rt, e, a in (
        ("mlx-swift", "ValueError: Model type lfm3 not supported.", None),
        ("mlx-swift", "ValueError: Received 600 parameters not in model: \nlanguage_model.model.x", None),
        ("mlx-swift", "ValueError: The model at ~/x requires importing and running a custom model file", None),
        ("mlx-swift", "RuntimeError: out of memory", None),
        ("mlx-swift", "ValueError: Received 1 parameters not in model: \nmodel.nrom.weight", None), ("litert-lm", "ValueError: Model type x not supported.", None),
        ("mlx-swift", "ValueError: Model type lfm3 not supported.", four("", "")))],
       ["not loaded"] * 3 + ["fail"] * 4, "a folder mlx-lm cannot load has no verdict; every other error is a fail")
    eq(ac.verdict({"result": "pass", "answers": [{"question": ac.QUESTIONS[0][0], "text": "Paris", "hit_the_limit": False}]}),
       "fail", "a record with one answer is no pass")
    for line in ("Copyright 2026 Acme. Distribution is limited exclusively to universities.",
                 "Copyright (c) 2026 Acme - No redistribution",
                 "Copyright (c) 2026 Acme Research — Distribution requires prior written permission.",
                 "Copyright 2026 Acme Research - Resale forbidden.",
                 "Copyright 2026 Acme Research- Resale forbidden.",
                 "Copyright 2026 Acme Research-Resale Forbidden",
                 "Copyright 2026 ACME ALL SALES BANNED.",
                 "Copyright 2026 Acme AI Distribution Needs Written Consent."):
        eq(ml.standard_licence((line + "\n\n" + real_mit_terms()).encode()), None, "terms on an MIT copyright line")
    for line in ("Copyright (c) 2026 Acme AI Confidential and Proprietary.", "Copyright (c) 2026 Acme AI Citation Mandatory.",
                 "Copyright (c) 2026 Acme Research, Inc."):
        eq(ml.standard_licence((line + "\n\n" + real_mit_terms()).encode()), None, "a holder no person has read")
    eq(ml.standard_licence(("MIT License\n\n" + real_mit_terms()).encode()), None, "an MIT text that names no holder")
    eq(ml.standard_licence(("Copyright 2024 Alibaba Cloud\n\n" + real_mit_terms().replace("publish, distribute",
       "~~publish, distribute~~")).encode()), None, "struck-out words in an MIT text")
    for line in ("Copyright 2024 Alibaba Cloud", "Copyright 2026 XHToken."):
        eq(ml.standard_licence((line + "\n\n" + real_mit_terms()).encode()), "mit", "a plain MIT copyright line")
    mit = "MIT License\n\nCopyright (c) 2026 Someone\n\nPermission is hereby granted, free of charge, without restriction"
    eq(ml.standard_licence((mit + "\nUse limited to educational institutions.").encode()), None, "an MIT text with a term added")
    real = Path("/usr/share/common-licenses/Apache-2.0")
    if real.exists():
        for text in (real.read_text(), real.read_text().replace("http://", "https://")):
            eq(ml.standard_licence(text.encode()), "apache-2.0", "the standard Apache-2.0 text")
    real = Path(__file__).resolve().parents[1] / "LICENSE"
    if real.exists() and ml.standard_licence(real.read_bytes()):
        apache = Path("/usr/share/common-licenses/Apache-2.0")
        if apache.exists():
            text = apache.read_text().replace("Licensed under the Apache License", "Distribution prohibited.\nLicensed under the Apache License", 1)
            eq(ml.standard_licence(text.encode()), None, "a line added under the Apache appendix's copyright line")
            text = apache.read_text().replace("[yyyy] [name of copyright owner]", "2026 Acme. Distribution is limited to universities.")
            eq(ml.standard_licence(text.encode()), None, "terms on the Apache appendix's copyright line")
        for extra in ("Use limited to educational institutions.\n", "商用利用禁止。\n"):
            eq(ml.standard_licence(extra.encode() + real.read_bytes()), None, "a term in front of a standard text")
            eq(ml.standard_licence(real.read_bytes() + extra.encode()), None, "a term after a standard text")

    d = ml.load()
    eq(ml.check(d), [], "the committed list passes its check")
    rows = ml.export(d)
    by_id = {m["id"]: m for m in d["models"]}
    want = sorted((i, s) for s, ids in ml.counts(d)["complete_and_answers_passed"].items() for i in ids
                  if not by_id[i].get("retired"))
    eq(sorted((r["id"], r["set"]) for r in rows), want,
       "export gives exactly the complete sets whose files all passed, one row each")
    keys = ("repo", "file", "revision", "sha256", "bytes", "set")
    eq(all(set(r["files"]) == {rt for rt in mf.RUNTIMES + mf.EXTRA_RUNTIMES if ml.pick(by_id[r["id"]], r["set"], rt)} and all(
        r["files"][rt] == {k: ml.pick(by_id[r["id"]], r["set"], rt).get(k) for k in keys} and r["files"][rt]["set"] == r["set"]
        for rt in r["files"]) for r in rows), True, "each exported file is, field for field, the file a row of that set runs")
    eq(json.loads(json.dumps(rows)) == rows, True, "the export is plain JSON")
    import unittest, model_bits_selftest  # noqa: E401 - run here, so the one CI step covers it
    ran = unittest.TextTestRunner(verbosity=0).run(unittest.defaultTestLoader.loadTestsFromModule(model_bits_selftest))
    eq((ran.testsRun > 0, ran.wasSuccessful()), (True, True), "model_bits_selftest.py")
    cut_cases(d)
    rung_cases(d)
    with tempfile.TemporaryDirectory() as tmp:
        try:
            gpu_form_cases(d)
            extra_runtime_cases(d, Path(tmp))
        finally:
            ml.records.cache_clear()
    intake_cases()
    conversion_cases()
    failed = {sha for (_, sha, _), got in ml.records().items() if any(a["result"] == "fail" for a in got.values())}
    i = next(i for i, m in enumerate(d["models"]) if "complete" in [ml.set_state(m, s) for s in mf.SETS]
             and not m.get("rows_in") and not any(f["sha256"] in failed for f in m["files"]))
    s = next(s for s in mf.SETS if ml.set_state(d["models"][i], s) == "complete")

    def broken(edit) -> bool:
        c = copy.deepcopy(d)
        edit(c["models"][i])
        return bool(ml.validate(c))

    eq(broken(lambda m: None), False, "the copy is sound before it is broken")
    eq(broken(lambda m: m.pop("base_revision", None)), False, "an older entry needs no base revision")
    eq(broken(lambda m: m.update(base_revision="Ab01" * 10)), False, "a base revision takes 40 hex digits")
    for revision in (None, 1, "a" * 39, "a" * 41, "z" * 40):
        eq(broken(lambda m: m.update(base_revision=revision)), True, f"invalid base revision {revision!r} is refused")
    for minutes in (0, -1, True, 1.5, "18"):
        eq(broken(lambda m: m.update(mac_row_minutes=minutes)), True, f"invalid Mac row estimate {minutes!r} is refused")
    eq(broken(lambda m: m["files"][0].update(set="w4" if m["files"][0]["set"] != "w4" else "w8")), True,
       "a set the bits do not support is an error")
    eq(broken(lambda m: m["files"][0].update(sha256="0" * 64)), True, "a file whose bits were never read is an error")
    eq(broken(lambda m: m.update(why=[])), True, "a model with no reason is an error")
    own = "other/" + d["models"][i]["base"].split("/")[1]
    eq(broken(lambda m: m.update(mlx_repos=[own + "-MLX-4bit", own.upper() + "-MLX-4bit"])), True, "one repo in two spellings is refused")
    for repo, bad in ((own + "-MLX-4bit", False), ("other/Another-Model-MLX-4bit", True), (own + "-MLX-4bit/", True), (own, True),
                      (own + "-MLX-4bit/tree/main", True), (own.split("/")[1] + "-MLX-4bit", True), (d["models"][i]["base"], True),
                      (mf.made_name(d["models"][i]["base"], "mlx-swift", "w4"), True)):
        eq(broken(lambda m: m.update(mlx_repos=[repo])), bad, f"mlx_repos {repo} is {'refused' if bad else 'taken'}")
    for table, held in (("matrices/dashboard-samebits-v1-*.cells", ["minicpm5-2b"]), ("matrices/no-such-table.cells", [])):
        c = copy.deepcopy(d)
        for m in c["models"]:
            m["rows_in"] = table
        named = {e.split(":")[0] for e in ml.validate(c) if "no row there runs" in e}
        eq(len(named), len(c["models"]) - len(held), f"rows_in {table} is refused for every model without a row in it")
    eq(broken(lambda m: m["sets"][s].update({"llama.cpp": []})), True, "an emptied place in a set is an error")
    c = copy.deepcopy(d)
    x, y = (next(m for m in c["models"] if m["base"] == b) for b in ("LiquidAI/LFM2.5-1.2B-Instruct", "LiquidAI/LFM2.5-1.2B-Thinking"))
    fx, fy = (next(n for n, f in enumerate(m["files"]) if f["runtime"] == "litert-lm" and f["set"] == "w8") for m in (x, y))
    x["files"][fx], y["files"][fy] = y["files"][fy], x["files"][fx]
    eq(any("name is that of" in e for e in ml.validate(c)), True, "a sibling model's file of the same size is an error")
    eq(broken(lambda m: m["files"].append(dict(m["files"][0]))), True, "a file listed twice is an error")
    eq(broken(lambda m: m["files"][0].update(answers={"cpu": {"result": "pass", "on": "x", "date": "x", "record": "none.json"}})), True,
       "a pass without its record is an error")
    c = copy.deepcopy(d)
    m = c["models"][i]
    c["models"] = [m]
    for f in m["files"]:
        f["answers"] = {"cpu": {"result": "pass"}}
    eq(len(ml.platform_rows(c, "android")[1]) > 0, True, "a complete set whose files passed gets rows")
    for f in m["files"]:
        if f["runtime"] == "mlx-swift":
            f["answers"] = {"cpu": {"result": "pass"}, "gpu": {"result": "fail"}}
    eq([len(ml.platform_rows(c, p)[1]) for p in ml.PLATFORMS], [0, 0, 0], "no rows anywhere when one runtime's files failed")
    other = {"repo": "litert-community/Qwen3-0.6B", "file": "dynamic_int8.litertlm", "runtime": "litert-lm"}
    compiled = {("litert-community/Qwen3-0.6B", "Qwen3-0.6B.litertlm"): "litert-community/Qwen3-0.6B/dynamic_int8"}
    eq(ml.catalog_id(other, compiled), "litert-community/Qwen3-0.6B/dynamic_int8.litertlm", "an id in use is not given to another file")
    # public GGUF names: the model's name, an optional bits word, then Q4_0, Q8_0 or Q4_K
    for name, want in (("Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf", True), ("Muse-Glimmer-1.5-30B-Q4_0.gguf", True),
                       ("Muse-Glimmer-1.5-30B-Q8_0-00001-of-00002.gguf", True), ("Q4_K.gguf", True),
                       ("Muse-Glimmer-1.5-30B-Q4_K_M.gguf", False), ("Muse-Glimmer-1.5-30B-INT2-Q4_K.gguf", False),
                       ("dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf", False), ("mmproj-Muse-Glimmer-1.5-30B-INT4.gguf", False),
                       ("Muse-Glimmer-1.5-30B-assistant-Q4_K.gguf", False)):
        eq(mf.gguf_name(name, "meta-models/Muse-Glimmer-1.5-30B"), want, f"a public GGUF named {name}")
    for name, want in (("Other-Model/Q4_K.gguf", False), ("Muse-Glimmer-1.5-30B-assistant/Q4_0.gguf", False),
                       ("Q8_0/Muse-Glimmer-1.5-30B-Q8_0-00001-of-00002.gguf", True)):
        eq(mf.gguf_name(name, "meta-models/Muse-Glimmer-1.5-30B"), want, f"a public GGUF at {name}")
    for name, want in (("Ling-3.0-tiny-int4-Q4_0.gguf", True), ("Ling-3.0-tiny-int4-int4-Q4_0.gguf", True),
                       ("Ling-3.0-tiny-Q4_0.gguf", False)):
        eq(mf.gguf_name(name, "inclusionAI/Ling-3.0-tiny-int4"), want, f"a model named with a bits word: {name}")
    # files made for this bench: a GGUF one folder deep, in the folder named as the base model's own name
    for path, want in (("Qwen3-0.6B/a-Q4_0.gguf", True), ("Qwen3-0.6B-Base/a.gguf", False), ("Qwen3/a.gguf", False),
                       ("Qwen3-0.6B/x/a.gguf", False), ("Qwen3-0.6B/LICENSE", False), ("a.gguf", False)):
        eq(mf.made_file(path, "Qwen/Qwen3-0.6B"), want, f"a made file at {path}")
    c = copy.deepcopy(d)
    m = c["models"][i]
    g = next(f for f in m["files"] if f["runtime"] == "llama.cpp")
    for path, bad in ((f"{m['base'].split('/')[1]}/x.gguf", False), ("Other/x.gguf", True), (f"{m['base'].split('/')[1]}/x.bin", True)):
        g.update(repo=mf.MADE_REPO, file=path)
        m["litert_repos"] = [mf.MADE_REPO]
        eq(any(mf.MADE_REPO in e and "folder" in e for e in ml.validate(c)), bad, f"a made file at {path} is {'refused' if bad else 'taken'}")
    m["follow"] = [{"ref": f"{mf.MADE_REPO}/x.litertlm", "on": ["android"]}]
    errs = ml.validate(c)
    eq(any("holds no LiteRT-LM file" in e for e in errs) and any("follow" in e and "holds none" in e for e in errs), True,
       "the made-files repo is no LiteRT-LM alias, and no follow ref may point into it")
    # MLX folders made for this bench: one repo each, <owner>/<model>-MLX-<set>, the set its bits say
    for repo, want in (("mlboydaisuke/Qwen3-0.6B-MLX-w4h8", True), ("mlboydaisuke/Qwen3-0.6B-MLX-w5", False),
                       ("mlboydaisuke/Qwen3-0.6B-Base-MLX-w4", False), ("other/Qwen3-0.6B-MLX-w4", False)):
        eq(mf.made_mlx(repo, "Qwen/Qwen3-0.6B"), want, f"a made MLX repo {repo}")
    c = copy.deepcopy(d)
    m = c["models"][i]
    x = next(f for f in m["files"] if f["runtime"] == "mlx-swift")
    own = m["base"].split("/")[1]
    for repo, bad in ((f"{mf.MADE_MLX_OWNER}/{own}-MLX-{x['set']}", False), (f"{mf.MADE_MLX_OWNER}/Other-MLX-{x['set']}", True),
                      (f"{mf.MADE_MLX_OWNER}/{own}-MLX-{'w8' if x['set'] != 'w8' else 'w4'}", True)):
        x["repo"] = repo
        eq(any("made for the bench" in e for e in ml.validate(c)), bad, f"a made MLX repo {repo} is {'refused' if bad else 'taken'}")
    m["litert_repos"] = [f"{mf.MADE_MLX_OWNER}/{own}-MLX-w4"]
    m["follow"] = [{"ref": f"{mf.MADE_MLX_OWNER}/{own}-MLX-w4/x.litertlm", "on": ["android"]}]
    errs = ml.validate(c)
    eq(any("holds no LiteRT-LM file" in e for e in errs) and any("follow" in e and "holds none" in e for e in errs), True,
       "a made MLX repo is no LiteRT-LM alias, and no follow ref may point into it")
    # not_made: a reason as text, printed beside a model with no complete set
    c = copy.deepcopy(d)
    m = next(x for x in c["models"] if not x.get("retired") and "complete" not in
             {ml.set_state(x, s) for s in mf.SETS})
    m["not_made"] = ""
    eq(any("not_made" in e for e in ml.validate(c)), True, "an empty not_made is refused")
    m["not_made"] = "mlx-lm 0.32.2 does not know its model type"
    eq(any("not_made" in e for e in ml.validate(c)), False, "a not_made reason is taken")
    eq(any("No file is made for it: mlx-lm 0.32.2 does not know its model type" in l for l in ml.platform_rows(c, "mac")[0]), True,
       "the table prints the not_made reason")
    # followed files: rows on the named platforms in the weekly table only, whether the model is in the round or not
    c = copy.deepcopy(d)
    m = c["models"][i]
    c["models"] = [m]
    repo = next(f["repo"] for f in m["files"] if f["runtime"] == "litert-lm")
    m["follow"] = [{"ref": f"{repo}/new_gpu.litertlm", "on": ["mac", "android"]}]
    for weekly_round in (True, False):
        m["weekly_round"] = weekly_round
        rows = {p: [x for x in ml.platform_rows(c, p, True)[0] if "new_gpu" in x] for p in ml.PLATFORMS}
        eq([len(rows[p]) for p in ml.PLATFORMS], [len(ml.TASKS["mac"]), 0, len(ml.TASKS["android"])],
           f"a followed file runs on its platforms each round (weekly round {weekly_round})")
        eq([x for p in ml.PLATFORMS for x in ml.platform_rows(c, p, False)[0] if "new_gpu" in x], [],
           "a followed file is not in the on-change table")
    eq("file=new_gpu.litertlm" in rows["android"][0] and "backend=gpu" in rows["android"][0], True, "an Android follow row names the file, GPU")
    eq(any(e["id"] == f"{repo}/new_gpu" for e in json.loads(ml.catalog(c))["litert-lm"]), True, "a Mac follow file is in the catalog")
    eq(ml.covers(m, f"{repo}/new_gpu"), True, "a followed file's id is the model's")
    m["weekly_round"] = True
    for f in m["files"]:
        f["answers"] = {"cpu": {"result": "pass"}}
    same = next((ml.ref_of(f) for f in ml.platform_rows(c, "android", True)[1] if f["runtime"] == "litert-lm"), None)
    if same:
        m["follow"] = [{"ref": same, "on": ["mac", "android"]}]
        lines = [x for p in ml.PLATFORMS for x in ml.platform_rows(c, p, True)[0] if not x.startswith("#") and x]
        eq(len(lines), len(set(lines)), "a followed file that a same-bits row runs is not written twice")
    big = copy.deepcopy(m)
    big.update(params_b=4.5, follow=[{"ref": f"{repo}/new_gpu.litertlm", "on": ["mac", "android"]}])
    eq(all("cooldown=300" in x for x in ml.follow_rows(big, "mac") + ml.follow_rows(big, "android") if x and not x.startswith("#")),
       True, "a followed file of a 3B model rests before each row")
    # an id of the app's catalog that names a file other than its own last part (Qwen3-0.6B/dynamic_int8 -> Qwen3-0.6B.litertlm)
    clash = [(f"{r}/{f}", i) for (r, f), i in ml.compiled_ids().items()
             if i.count("/") == 2 and f.endswith(".litertlm") and f"{r}/{f}" != f"{i}.litertlm"]
    eq(bool(clash), True, "the app's catalog has an id that is not its file's name")
    meant, cid = clash[0]
    m["litert_repos"] = sorted(set(m.get("litert_repos", [])) | {cid.rsplit("/", 1)[0]})
    m["follow"] = [{"ref": f"{cid}.litertlm", "on": ["mac"]}]
    eq(any("already means" in e for e in ml.validate(c)), True, "a follow id that the app's catalog gives another file is an error")
    for bad in ({"ref": "elsewhere/repo/x.litertlm", "on": ["mac"]}, {"ref": f"{repo}/x.bin", "on": ["mac"]},
                {"ref": f"{repo}/x.litertlm", "on": ["windows"]}):
        m["follow"] = [bad]
        eq(any("follow" in e for e in ml.validate(c)), True, f"a bad follow entry is an error: {bad}")
    # gaps: the GGUF and MLX files to make, for models of interest only
    c = copy.deepcopy(d)
    c["make_skip"] = {}  # the list's own entries would leave out the set this case picks
    m = next(x for x in c["models"] if not x.get("retired") and x["licence"].get("read") and any(
        ml.members(x, s, "litert-lm") and not ml.members(x, s, "llama.cpp") for s in mf.SETS))
    c["models"] = [m]
    s = next(s for s in mf.SETS if ml.members(m, s, "litert-lm") and not ml.members(m, s, "llama.cpp"))
    want = {"id": m["id"], "set": s, "runtime": "llama.cpp"}
    has = lambda: any(all(g[k] == v for k, v in want.items()) for g in ml.gaps(c))  # noqa: E731
    m["why"] = ["pipeline"]
    eq(has(), False, "a pipeline-only model gets no made file")
    m["why"] = ["pipeline", "named"]
    eq(has(), True, "a named model gets its missing GGUF")
    c["make_skip"] = {m["base"].upper(): "a person decided"}
    eq(has(), False, "make_skip, in any case, keeps a model out")
    c["make_skip"] = {m["base"]: ""}
    eq(any("make_skip" in e for e in ml.validate(c)), True, "a make_skip entry needs its reason")
    c["make_skip"] = {f"{m['base']} {s} llama.cpp".upper(): "the made file does not load"}
    eq(has(), False, "a make_skip entry of one set and runtime keeps that gap out")
    eq(any(g["id"] == m["id"] and g["set"] == s and g["runtime"] == "mlx-swift" for g in ml.gaps(c))
       or bool(ml.members(m, s, "mlx-swift")), True, "and only that runtime's")
    c["make_skip"] = {}
    read = m["licence"]["read"]
    m["licence"]["read"] = None
    eq(has(), False, "an unread licence makes nothing")
    m["licence"]["read"] = read
    tied = copy.deepcopy(m)
    tied["files"] = [f for f in m["files"] if f["runtime"] == "litert-lm"]
    other = next(f for x in d["models"] for f in x["files"] if f["runtime"] == "llama.cpp")
    bits = json.loads(mf.BITS_FILE.read_text())
    tie = next(h for h, b in bits.items() if b.get("tied_head") and b["format"] == "gguf")
    tied["files"].append({**other, "sha256": tie, "set": "w8"})
    lone = [f for f in tied["files"] if f["runtime"] == "litert-lm"]
    tied["files"] = lone + [{**lone[0], "set": "w4e8"}]
    c["models"] = [tied]
    eq(any(g["set"] == "w4e8" for g in ml.gaps(c)), True, "an untied model's w4e8 set is made")
    tied["files"].append({**other, "sha256": tie, "set": "w8"})
    eq(any(g["set"] == "w4e8" for g in ml.gaps(c)), False, "a tied model's w4e8 set is not made")
    eq([mb.mlx_group(n) for n in ("backbone.embeddings", "model.vision.position_embeddings", "lm_head")],
       ["embedding", "body", "head"], "an MLX embedding named backbone.embeddings is the embedding")
    return 0


if __name__ == "__main__":
    sys.exit(main())
