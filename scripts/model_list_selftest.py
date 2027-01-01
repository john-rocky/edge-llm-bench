#!/usr/bin/env python3
"""Selftest of scripts/model_bits.py, model_files.py and model_list.py: no network, no model, no device.

Small GGUF and safetensors files with known bits are written to a temporary folder and read back; the set rule, the
name rule and the list's checks are run on cases made to fail. Exit 1 on the first wrong answer.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import re
import struct
import sys
import tempfile
import types
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answer_check as ac  # noqa: E402
import compare_starts  # noqa: E402
import model_bits as mb  # noqa: E402
import model_files as mf  # noqa: E402
import model_list as ml  # noqa: E402
import reasons  # noqa: E402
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
        real = mb.litertlm_sections, mb.tflite_weights, mb.program_weights
        mb.program_weights = lambda src, begin, end: []      # none of these files has a Core AI program
        mb.litertlm_sections = lambda src: [{"begin": i, "end": 0, "kind": 3, "items": {"model_type": k}} for i, k in enumerate(order)]
        mb.tflite_weights = lambda src, begin, end: sections[order[begin]]
        src = type("Src", (), {"read": staticmethod(lambda pos, size: b"TFL3")})
        try:
            return mb.read_litertlm(src)
        finally:
            mb.litertlm_sections, mb.tflite_weights, mb.program_weights = real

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


def add_cases() -> None:
    """`add` with a name the Hub does not have, or with no Hub: one sentence, exit 1, nothing written."""
    def said(error, *argv):
        def hub(path):
            raise error(path)
        with patch.object(mb, "hub_json", hub), patch.object(sys, "argv", ["model_list.py", "add", *argv, "--why", "named"]), \
                patch.object(mf, "write_text", side_effect=AssertionError("a file was written")), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            return ml.main(), err.getvalue()
    def missing(path):
        return urllib.error.HTTPError(f"{mb.HUB}/api/{path}", 401, "Unauthorized", {}, io.BytesIO())
    eq(said(missing, "test/typo"), (1, "nothing written: test/typo: the Hugging Face Hub has no such model, or it is gated (HTTP 401)\n"),
       "add: a mistyped name ends in one sentence")
    eq(said(missing, "test/Toy", "--mlx-repo", "other/Toy-4bit")[1].split(": ")[1], "other/Toy-4bit", "... a mistyped --mlx-repo too, by its own name")
    eq(said(missing, "test/Toy", "--same-weights", "other/Toy-2bit", "compared")[1].split(": ")[1], "other/Toy-2bit", "... a mistyped package of --same-weights too")
    code, words = said(lambda path: urllib.error.URLError("no route to host"), "test/toy")
    eq((code, "did not answer" in words and "run the command again" in words, words.count("\n")), (1, True, 1), "add: no network is said as that")


def mlx_type_cases() -> None:
    """An MLX folder whose stored bits have no type of model is read again, one with a type and a file of another runtime are not."""
    bits = {"format": "mlx", "bpw": 4.5, "tied_head": True, "groups": {}, "architecture": "toy"}
    for name, stored, reads in (("", {"format": "mlx"}, 1), ("", {"format": "mlx", "model_type": "toy"}, 0), ("", None, 1), ("a.gguf", {"format": "gguf"}, 0)):
        known = {"k": dict(stored)} if stored else {}
        with patch.object(mf, "weight_files", return_value=("c" * 40, {"w": {"size": 1}}, {})), \
                patch.object(mf, "identity", return_value={"sha256": "k"}), \
                patch.object(mb, "read_model", return_value=bits) as read:
            mf.read_candidate("x/M", name, known)
        eq((read.call_count, known["k"].get("model_type")), (reads, None if name else "toy"), f"the type of an MLX model: {name or 'a folder'} with {stored}")


def mlx_fetched_cases() -> None:
    repo, revision = "mlx-community/granite-4.0-350m-8bit", "eb6deff30cdaa82dfa4214e6ffb62788d491854a"
    shas = {"model.safetensors": "a" * 64, "config.json": "b" * 64}
    fetched = mb.content_key(shas)
    merges = b"test merges"
    whole = mb.content_key({**shas, "merges.txt": hashlib.sha256(merges).hexdigest()})
    plain = {name: {"size": 1, "sha256": sha} for name, sha in shas.items()}
    files = {**plain, "merges.txt": {"size": len(merges), "sha256": None}}
    with patch.object(mb, "hub_files", return_value=(revision, files)) as hub, \
            patch.object(mb, "open_hub", return_value=io.BytesIO(merges)) as read:
        candidate = mf.read_candidate(repo, "", {whole: {"model_type": "granitemoehybrid"}})
    eq((candidate["sha256"], candidate["fetched_sha256"]), (whole, fetched), "an MLX entry keeps both keys from the same files")
    eq((hub.call_count, read.call_count), (1, 1), "the listing and the file missing its checksum are each read once")

    other = "mlx-community/plain-8bit"
    entry = {"runtime": "mlx-swift", "repo": repo, "file": "", "revision": revision, "sha256": whole}
    no_merges = dict(entry, repo=other, sha256=fetched)
    d = {"models": [{"base": "org/model", "params_b": 1, "files": [entry, no_merges]}]}
    listings = {repo: {**files, "merges.txt": {"sha256": hashlib.sha256(merges).hexdigest()}},
                other: {**plain, "model.safetensors": {"sha256": "0" * 64}}}
    with tempfile.TemporaryDirectory() as tmp, patch.object(ml, "LIST", Path(tmp) / "tracked-models.json"), \
            patch.object(mb, "hub_files", side_effect=lambda repo, rev: (rev, listings[repo])) as hub:
        ml.save(d)
        before = ml.LIST.read_bytes()
        raises("a changed MLX folder is refused", lambda: ml.backfill_fetched(d), "does not match")
        eq((ml.LIST.read_bytes(), "fetched_sha256" in entry), (before, False), "a mismatch leaves every entry as it was")
        listings[other] = plain
        hub.reset_mock()
        eq(ml.backfill_fetched(d), 1, "only the folder with merges.txt gets a fetched checksum")
        eq([c.args for c in hub.call_args_list], [(repo, revision), (other, revision)], "the backfill reads pinned revisions")
        eq(ml.load()["models"][0]["files"], [dict(entry, fetched_sha256=fetched), no_merges], "the backfill saves the fetched checksum")


def intake_cases() -> None:
    """The Hub replaced by a table. After each healthy step: no listed file names content its path no longer holds, no
    published readable file is missing, and the intake exits well only when nothing is left."""
    hub = {"litert-community/A": {"a.litertlm": "1"}, "mlboydaisuke/B": {"b.litertlm": "2"}}
    tags, kinds = {"litert-community/A": "x/A", "mlboydaisuke/B": "x/B"}, {}
    tests = "mlboydaisuke/gemma-4-E2B-it-litert-lm-rope-composite"
    hub[tests], tags[tests] = {"test.litertlm": "0"}, "x/A"
    transient, lasting = {"litert-community/A/a.litertlm"}, set()
    real = mb.hub_pages, ml.add, ml.save, ml.validate
    d = {"models": [], "intake_skip": {}}

    def pages(path: str):
        if "/tree/" in path:
            return [{"path": p, "lfs": {"oid": o}} for p, o in hub["/".join(path.split("/")[1:3])].items()]
        return [{"id": r, "sha": "c", "tags": [f"base_model:{tags[r]}"] if tags.get(r) else [], "pipeline_tag": kinds.get(r, "text-generation"),
                 "siblings": [{"rfilename": p} for p in f]} for r, f in hub.items() if f"author={r.split('/')[0]}&" in path]

    def add(d, base, why, name, today, repos, quiet=False, exclude=frozenset()):
        m = {"base": base, "files": [], "unread": [], "litert_repos": list(repos),
             **{k: v for x in d["models"] if x["base"] == base for k, v in x.items() if k == "same_weights"}}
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
            eq(any(tests in m["litert_repos"] for m in d["models"]), False, "intake leaves a test repository out")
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
            hub["litert-community/A2"], tags["litert-community/A2"], kinds["litert-community/A2"] = {"q.litertlm": "11"}, "x/A-mlx-2bit", "image-text-to-text"
            eq(run()[1:], (True, []), "a card of another package that is no text model's brings nothing in")
            a = next(x for x in d["models"] if x["base"] == "x/A")
            eq("litert-community/A2" in a["litert_repos"], False, "... and belongs to no model")
            a["same_weights"] = {"x/A-mlx-2bit": "compared"}
            eq((run(), run()), ((1, True, []), (0, True, [])), "a package with the same weights: its LiteRT-LM files belong to the model")
            a = next(x for x in d["models"] if x["base"] == "x/A")
            eq(("litert-community/A2" in a["litert_repos"], "11" in {f["sha256"] for f in a["files"]}, [x["base"] for x in d["models"] if "2bit" in x["base"]]),
               (True, True, []), "... and stay with it at the next intake, and no second model comes in")
            hub["litert-community/G"], tags["litert-community/G"] = {"g.litertlm": "12"}, "x/G"
            eq((run(), run()), ((1, True, []), (0, True, [])), "one more model comes in")
            kinds["litert-community/G"] = "image-text-to-text"
            eq((run(), run()), ((0, True, []), (0, True, [])), "a listed model stays when its card is no text model's")
            hub["litert-community/G"] = {"g.litertlm": "13"}
            eq((run(), run()), ((1, True, []), (0, True, [])), "... and its file is read again when it is replaced")
            d["intake_skip"]["x/G"] = "not wanted"
            run()
            eq("x/G" in {x["base"] for x in d["models"]}, False, "... but not when a person skips it")
        finally:
            mb.hub_pages, ml.add, ml.save, ml.validate = real
            mf.sets_of = sets_of
            ml.coverage = coverage
            ml.read_licence = licence


def not_asked_cases() -> None:
    """A tag on the Hub takes no model out of the counting: `add` counts it and says which tag it saw. `check` reads the lines that people wrote."""
    right = ml.right_answers
    eq(ml.not_asked_errors(ml.load()), [], "models/not-asked.tsv holds")
    eq({x["model"] for x in right.not_asked_lines(ml.ROOT)} >= {"hy-mt3-1.8b", "minicpm-ocr-1.0", "minitranslator-2b", "xiaomi-ocr-0"}, True, "the models of one job are named")
    kept = {m["id"] for m in ml.load()["models"] if right.not_asked(ml.ROOT, m["name"])}
    eq(kept, {x["model"] for x in right.not_asked_lines(ml.ROOT)}, "only the models with a line are not asked")
    with tempfile.TemporaryDirectory() as temp:
        root, table = Path(temp), Path(temp) / right.NOT_ASKED
        table.parent.mkdir()
        head = "# what this is for\nmodel\tjob\tpage\twords\tread_on\n"
        table.write_text(head + "job\ttranslation\thttps://example.org\tour words\t2026-12-26\n")
        # General models that carry a tag, one made for a job without its line yet, one with its line, and one without a tag.
        pages = {"MiniCPM-V-4": {"pipeline_tag": "image-text-to-text", "tags": ["vision", "ocr"]}, "t5-base": {"pipeline_tag": "translation", "tags": ["translation"]},
                 "Loose": {"pipeline_tag": "text-generation", "tags": ["translation", "ocr"]}, "Read-OCR": {"pipeline_tag": "image-text-to-text", "tags": ["ocr"]},
                 "Job": {"pipeline_tag": "translation"}, "Plain": {"pipeline_tag": "text-generation"}}
        hub = {f"models/x/{n}": {"id": f"x/{n}", "sha": "a" * 40, "createdAt": "2026-01-01", "siblings": [], **more} for n, more in pages.items()}
        d, before = {"models": []}, table.read_text()
        with patch.object(ml, "ROOT", root), patch.object(mb, "hub_json", side_effect=hub.__getitem__), patch.object(mf, "candidates", return_value={}):
            def said(name, **more):
                return ml.note_one_job(ml.add(d, f"x/{name}", ["core"], None, "2026-01-01", known={}, **more))
            right.not_asked_lines.cache_clear()
            words = {n: said(n) for n in pages}
            eq(table.read_text(), before, "no tag writes a line")
            table.with_name("tracked-models.json").write_text(json.dumps(d))
            right.not_asked.cache_clear()
            eq([n for n in pages if right.not_asked(root, n)], ["Job"], "... so every model without a line is asked, a general one with a tag too")
            eq({n: x.partition(" has ")[2].partition(": if")[0] for n, x in words.items()},
               {"MiniCPM-V-4": "the tag ocr", "t5-base": "the task translation", "Loose": "the tag translation and the tag ocr", "Read-OCR": "the tag ocr", "Job": "", "Plain": ""},
               "one line names the tag, except where the model has its line or no such tag")
            eq(all("it needs a line in models/not-asked.tsv" in x and "\n" not in x for x in words.values() if x), True, "... and what a person does about it")
            eq(said("MiniCPM-V-4"), "", "a model that was in the list already is not named again")
            d["models"].clear()
            eq(said("MiniCPM-V-4", own_run=True), "", "nor is one in a comparison of its own")
            d["models"] = [{"id": "a"}]
            table.write_text(head + "a\ttranslation\thttps://x\tw\t2026-01-01\n" * 2 + "z\ttranslation\thttps://x\tw\t2026-01-01\na\t\thttps://x\tw\t2026-01-01\n")
            right.not_asked_lines.cache_clear()
            eq([x.split(": ", 1)[1] for x in ml.not_asked_errors(d)], ["a stands twice", "z is not in the list of models",
               "a: needs a job, the publisher's https page, its words and the day they were read"], "a line that cannot hold is an error")
    right.not_asked_lines.cache_clear()
    right.not_asked.cache_clear()
    for errors, want in (([], (0, True)), (["broken"], (1, False))):
        with patch.object(ml, "add", lambda d, *_, **__: d["models"][0]), patch.object(ml, "store", return_value=errors), patch.object(ml, "note_one_job", return_value="has the tag"), \
                patch.object(sys, "argv", ["model_list.py", "add", "x/New", "--why", "named"]), contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            got = ml.main(), "  has the tag\n" in out.getvalue()
        eq(got, want, "the add command says it after the list is written, and only then")
    with patch.object(ml, "validate", return_value=[]), patch.object(ml, "not_asked_errors", return_value=["a line that cannot hold"]):
        eq("a line that cannot hold" in ml.check(ml.load()), True, "check reads models/not-asked.tsv")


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
        eq(m["experts"], None, "add: a repo without a config.json gives no number of experts")
        info["siblings"] = [{"rfilename": "config.json"}]
        for answer, want, what in ((b'{"text_config": {"n_routed_experts": 64}}', 64, "add writes the number of experts by the config.json"),
                                   (401, 64, "add: a config.json behind a login leaves the number that is known"), (b"{}", 0, "add: a model without experts has 0")):
            def config(url):
                eq(url, f"{mb.HUB}/x/A/resolve/{info['sha']}/config.json", "add reads the config.json of the commit it lists")
                if answer == 401:
                    raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, io.BytesIO())
                return io.BytesIO(answer)
            with patch.object(mb, "open_hub", config):
                ml.add(d, "x/A", [], None, today, known={})
                eq(m["experts"], want, what)
                eq(ml.add({"models": []}, "x/A", ["core"], None, today, known={})["experts"], None if answer == 401 else want, what + ", for a new model too")
        info["siblings"] = []
        import render_leaderboard
        with patch.object(render_leaderboard, "experts_in_cache", {"x/A": 64}.get):
            eq(ml.add({"models": []}, "x/A", ["core"], None, today, known={}, own_run=True)["experts"], 64, "a comparison of a model on no list takes the number from the Hub cache")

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
    next(f for f in m["files"] if f["file"] == form)["answers"]["cpu"].update(result="fail", right=0, usable=False)
    eq(name(platform="mac"), plain, "a GPU form that failed its answers falls back to the plain file")
    next(f for f in m["files"] if f["file"] == plain)["answers"]["cpu"].update(result="fail", right=0, usable=False)
    eq([ml.pick(m, "w8", "litert-lm", platform=p) for p in ("mac", None)], [None, None], "and never to a v0190 file")
    m = copy.deepcopy(next(x for x in d["models"] if x["base"] == "Qwen/Qwen3.5-4B"))
    plain_file = next(f for f in m["files"] if f["file"] == plain)
    plain_file["answers"]["cpu"].update(result="fail", right=3)
    eq((ml.passed(plain_file), ml.all_right(plain_file)), (True, False), "a file with a wrong answer stays in, and is not all right")
    others = [f for f in m["files"] if f["runtime"] == "litert-lm" and f["set"] == "w8" and f is not plain_file and "gpu" not in f["file"]]
    m["files"] = [f for f in m["files"] if f not in others]
    eq(name(platform="ios") == plain, False, "a file with every answer right goes before it")
    m["files"] = [f for f in m["files"] if f["runtime"] != "litert-lm" or f is plain_file]
    eq(name(platform="ios"), plain, "and it runs where it is the only one")
    m = copy.deepcopy(next(x for x in d["models"] if x["base"] == "LiquidAI/LFM2.5-1.2B-Instruct"))
    plain, form = "LFM2.5-1.2B-Instruct_int8.litertlm", "LFM2.5-1.2B-Instruct_int8_v0200.litertlm"
    eq([name(platform="mac"), name(platform="mac", backend="cpu"), name(platform="ios"), name(platform="android"), name()],
       [form, plain, plain, plain, plain], "a _v0200 file is a GPU form of the pinned engine too")
    next(f for f in m["files"] if f["file"] == form)["answers"]["cpu"].update(result="fail", right=0, usable=False)
    eq(name(platform="mac"), plain, "a _v0200 file that failed its answers falls back too")
    choose_cases(d)
    week_cases(d)


def choose_cases(d: dict) -> None:
    """A file named by hand runs only on its platform, its set and the GPU, only when it passed, and says why."""
    d = copy.deepcopy(d)
    m = next(x for x in d["models"] if x["base"] == "openbmb/MiniCPM5-2B")
    m.pop("choose", None)
    m.pop("retired", None)
    m["weekly_round"] = False       # the table below is the one of the models outside the weekly round
    repo, plain, form, gptq = "litert-community/MiniCPM5-2B/", *(f"MiniCPM5-2B_int4{x}.litertlm" for x in ("", "_v0200", "_gptq_v0200"))
    name = lambda **kw: ml.pick(m, "w4e8", "litert-lm", **kw)["file"]
    eq(name(platform="mac"), form, "the plain recipe before a gptq one")
    m["choose"] = [{"on": "mac", "set": "w4e8", "ref": repo + gptq, "why": "the card names it for this GPU"}]
    eq([name(platform="mac"), name(platform="mac", backend="cpu"), name(platform="ios"), name(platform="android"), name()],
       [gptq, plain, plain, plain, plain], "a chosen file runs on its platform's GPU only")
    f = next(f for f in m["files"] if f["file"] == gptq)
    f["set"] = "w4"         # the Hub has a new content of it with other bits
    eq([name(platform="mac"), name(platform="android"), ml.choose_errors(m)], [gptq, plain, []], "also after a new content changed its bits")
    alone = {**m, "files": [x for x in m["files"] if x is f or x["runtime"] != "litert-lm"]}
    eq([ml.pick(alone, "w4e8", "litert-lm", platform=p) for p in ("mac", "android")], [f, None], "and where it was the only one of its runtime")
    f["set"] = "w4e8"
    eq(ml.pick(m, "w8", "litert-lm", platform="mac")["file"], "MiniCPM5-2B_int8_v0200.litertlm", "and in its set only")
    q = copy.deepcopy(next(x for x in d["models"] if x["base"] == "Qwen/Qwen3-1.7B"))
    for ref in q["sets"]["w4"]["mlx-swift"]:  # a runtime with one row: the weekly lists name no backend for it
        q["choose"] = [{"on": w, "set": "w4", "ref": ref, "why": "x"} for w in ("mac", "ios")]
        eq([ml.ref_of(ml.week_files(d, q, w)[1]["mlx-swift", ""]) for w in ("mac", "ios")], [ref] * 2, "a chosen file runs in the weekly lists too")
    m["rows_in_sets"] = ["w8"]
    text = "\n".join(ml.platform_rows(d, "mac", False)[0])
    eq(f"{repo}{gptq} is chosen by hand: the card names it for this GPU" in text, True, "the table says why")
    eq("# --- MiniCPM5-2B w8: its rows are in" in text and "# --- MiniCPM5-2B w4e8 ---" in text, True,
       "a hand-written table holds back only the sets it covers")
    mine = lambda: [e for e in ml.check(d) if "choose" in e or "rows_in_sets" in e]
    eq(mine(), [], "a choice with a reason is clean")
    for change, word in (({"why": " "}, "its reason"), ({"ref": repo + "gone.litertlm"}, "not a file of this model"), ({"on": "moon"}, "a platform")):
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
    next(f for f in m["files"] if f["file"] == gptq)["answers"]["cpu"].update(result="fail", right=0, usable=False)
    eq(name(platform="mac"), form, "a chosen file that failed its answers is not run")


def extra_runtime_cases(d: dict, root: Path) -> None:
    """Use a real checked set, a small Hub and the usual answer-record loader and cell validator."""
    m = copy.deepcopy(next(x for x in d["models"] if x["base"] == "Qwen/Qwen3-0.6B"))
    m.pop("week")   # the answers of its `also` stand with the real records
    m.pop("retired", None)
    d = {**d, "models": [m]}
    lit, gguf_file, mlx_file = [ml.pick(m, "w8", r) for r in mf.RUNTIMES]
    m.pop("litert_repos", None)     # the small Hub below holds these three files: the list may name others of this model
    m["files"] = [f for f in m["files"] if f["runtime"] != "litert-lm" or f["repo"] == lit["repo"]]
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
    whole = {"backend": "XnnpackBackend", "groups": {"body": {"width": "8", "forms": {"qint8, one scale per channel": 1.0}},
                                                     "embedding": {"width": "8", "forms": {}}}}
    for args, alias in (({"quantization.pt2e_quantize": "xnnpack_dynamic", "quantization.qmode": "null"},
                         "et1.5.1-xnnpack-dyn8-emb8"), ({"quantization.qmode": "null"}, "unsupported ExecuTorch recipe")):
        try:
            got = mf.recipe_options({**recipe, "export_args": args}, pte, et_sha, whole)["recipe"]
        except ValueError as exc:
            got = str(exc)
        eq(got, alias, "weights without a group size need the export's own word for how they were made")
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
            answers[0]["text"] = ""  # a claimed pass must be judged again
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
        eq(refresh(), ["core-ai"], "an empty answer keeps just that extra out of the tracked set")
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


def native_cases(d: dict) -> None:
    """native_rows: the forced 1,024 / 256 task in the weekly Android table."""
    def rows(m, weekly=True, platform="android", native=True):
        return [x.split() for x in ml.platform_rows({**d, "models": [m]}, platform, weekly)[0]
                if x.startswith(platform) and (x.split()[3] == ml.NATIVE_TASK) == native]

    on = [copy.deepcopy(m) for m in d["models"] if m.get("native_rows")]
    have = [m for m in on if rows(m)]
    eq(len(have) > 1, True, "the list has models with native_rows whose sets run")
    for m in have:
        mine = rows(m)
        sets = {s for s in mf.SETS if ml.set_state(m, s) == "complete" and all(ml.pick(m, s, r) for r in mf.RUNTIMES)}
        eq([(w[1], w[4] if w[1] == "litert-lm" else "") for w in mine],
           [("litert-lm", "backend=cpu"), ("litert-lm", "backend=gpu"), ("llama.cpp", "")] * (len(mine) // 3),
           f"{m['id']}: LiteRT-LM on both backends, then llama.cpp, set by set")
        eq(0 < len(mine) // 3 <= len(sets), True, f"{m['id']}: complete sets only")
        eq({("regime=warm" in w, "context-tokens=2048" in w) for w in mine if w[1] == "litert-lm"}, {(True, True)}, "LiteRT-LM warm")
        eq({("regime=warm" in w, "context-tokens=2048" in w) for w in mine if w[1] == "llama.cpp"}, {(False, False)},
           "llama-bench has its own passes and context")
        eq(rows(m, weekly=False), [], "not in the table of new models and versions")
        before = rows(m, native=False)
        off = {k: v for k, v in m.items() if k != "native_rows"}
        eq((rows(off), rows(off, native=False)), ([], before), "without the field: no such row, and every other row as it was")
        held = {**m, "weekly_round": False, "rows_in": "matrices/x.cells"}
        held.pop("rows_in_sets", None)
        eq(rows(held), mine, "also outside the weekly round and beside a hand-written table")
        follow = [w for w in rows(held, native=False) if "gpu" not in " ".join(w)]
        eq(follow, [], "which bring no other row in but the followed files, all on the GPU")
    wrong = copy.deepcopy(d)
    next(m for m in wrong["models"] if m.get("native_rows"))["native_rows"] = ["mac"]
    eq(any("native_rows" in e for e in ml.validate(wrong)), True, "native_rows is for Android")


def text_cases() -> None:
    row, experts = "mac litert-lm {} native-benchmark-1024x256 runs=4{}", "org/Some-26B-A4B-it-litert-lm"
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "matrices/rungs").mkdir(parents=True)
        (Path(temp) / "matrices/rungs/a.cells").write_text("\n".join((
            "# " + row.format(experts, ""), row.format(experts, " native-prompt=text"), row.format(experts, " forms=two-prompts"),
            row.format("org/gemma-E4B", ""), row.format(experts, "").replace("litert-lm", "llama.cpp", 1),
            f"mac litert-lm {experts} short-chat runs=4", row.format(experts, ""), row.format("org/plain", " file=x_moe.litertlm"))) + "\n")
        eq([e.split(": ")[0] for e in ml.without_text(Path(temp) / "matrices")], ["matrices/rungs/a.cells:7", "matrices/rungs/a.cells:8"],
           "a list that asks a mixture of experts for the repeated token is named, with its line")
        errors, warnings = ml.validate_cells.validate_file(str(Path(temp) / "matrices/rungs/a.cells"))
        eq([w.rpartition("/")[2] for w in warnings], [f"a.cells:{n}: {ml.ONE_TOKEN}" for n in (7, 8)], "the check of one list warns in the same words")
        eq([e for e in errors if "token" in e], [], "and refuses none: an earlier list can run again")
        (Path(temp) / "matrices/rungs/a.cells").write_text(row.format("zai-org/GLM-4.7-Flash", "") + "\n" + row.format("google/gemma-4-E2B-it", "") + "\n")
        eq([e.split(": ")[0] for e in ml.without_text(Path(temp) / "matrices")], ["matrices/rungs/a.cells:1"], "also one whose name does not say it")
    task = "native-benchmark-1024x256"
    eq([ml.native_prompt("litert-lm", task, ref, n) for ref, n in (("org/New", 64), ("org/New-A3B", 0), ("org/New-A3B", None), ("org/New", None))],
       [["native-prompt=text"], [], ["native-prompt=text"], []], "the number in a model's entry decides, and the name where there is none")
    d = ml.load()
    m = next(x for x in d["models"] if x.get("follow") and "mac" in x["follow"][0]["on"] and not x["experts"])
    for n in (0, 64):
        rows = [x for x in ml.follow_rows({**m, "experts": n}, "mac") if f" {task} " in x]
        eq((bool(rows), all("native-prompt=text" in x for x in rows)), (True, n > 0), "the rows of a new model get the text by its number of experts, before the list is written")
    for value, bad in ((None, 0), (0, 0), (64, 0), (-1, 1), ("64", 1), (True, 1)):
        eq(len([e for e in ml.validate({**d, "models": [{**x, "experts": value} if x is m else x for x in d["models"]]}) if "experts is" in e]), bad, f"experts {value!r}")
    with patch.object(ml, "load", lambda: {"models": [{"id": "a", "experts": 0}, {"id": "b", "experts": None}, {"id": "c"}]}), patch.object(ml, "check", lambda d: []), \
            patch.object(sys, "argv", ["model_list.py", "check"]), contextlib.redirect_stdout(io.StringIO()) as out:
        eq((ml.main(), out.getvalue().splitlines()[-1].split(": ")[1]), (0, "b, c"), "check names the models whose number of experts is not known")


def context_cases() -> None:
    model = ml.find(ml.load(), "granite-4.0-350m")
    granite = next(f for f in model["files"] if f["file"] == "granite-4.0-350m_q8_ekv1280.litertlm")
    why = "litertlm-static-max-num-tokens-1280-text-prompt-of-1024-can-be-longer"
    eq([ml.too_short(granite, task) for task in (ml.WEEK_TEXT, ml.WEEK_FORCED)], [[why], []],
       "Granite's 1,280 tokens fit the native counts and leave too little room for the text prompt")
    eq(reasons.reason_text(why), "the model file holds 1,280 tokens, too few if the 1,024-token text prompt runs long",
       "the text exclusion says what ran out of room")
    for tokens, want in ((1791, [why.replace("1280", "1791")]), (1792, [])):
        with patch.object(ml.litertlm_context, "listed", return_value={granite["sha256"]: {"fixed": True, "tokens": tokens}}):
            eq(ml.too_short(granite, ml.WEEK_TEXT), want, f"room for one and a half prompts and a reply in {tokens} tokens")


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
    sizes = {**ml.row_sizes(d), "unsloth/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_K_M.gguf": ml.ANCHOR_BYTES}
    room = {k: v["part_gb"] for k, v in d["devices"].items() if v.get("part_gb")}
    eq(sorted(room), ["pixel8a", "s26"], "the phones that cannot hold the whole table")
    eq([k for rows in parts for k, gb in room.items() if ml.row_gb(rows, sizes, k) > gb], [], "each part fits every one of them")
    eq(all(ml.row_gb(parts[0], sizes, k) < ml.row_gb(whole, sizes, k) for k in room), True, "and the whole table is larger")
    pair = ["android litert-lm r/a short-chat backend=cpu file=f", "android litert-lm r/a long backend=gpu file=f",
            "android llama.cpp r/b short-chat file=g exclude-on=p:too-large"]
    eq((round(ml.row_gb(pair, {"r/a/f": 2e9, "r/b/g": 5e9}, "p"), 3), round(ml.row_gb(pair, {"r/a/f": 2e9, "r/b/g": 5e9}, "q"), 3)),
       (4.0, 9.0), "a file counts once, once more for a CPU weight cache, and not where the phone leaves the row out")
    eq([ml.runs_on("android llama.cpp r/b short-chat file=g exclude-on=o:no-time;p,r:too-large", k) for k in ("o", "p", "q", "r")],
       [False, False, True, False], "exclude-on= names phones under several reasons")
    small = copy.deepcopy(d)
    small["devices"]["pixel8a"]["part_gb"] = 2
    raises("a set larger than a part stops the write", lambda: ml.android_cuts(small), "over the phone's part_gb")
    unsized = copy.deepcopy(d)
    for x in [x for m in unsized["models"] for x in m.get("follow", [])]:
        x.pop("bytes", None)
    raises("a file with no size stops the write", lambda: ml.android_cuts(unsized), "no size in the list")
    # a LiteRT-LM file is made for a number of tokens: a task that needs more of them does not run, whatever the row asks for
    made = {"a": {"tokens": 1024, "fixed": True}, "b": {"tokens": 1100, "fixed": True}, "c": {"tokens": 1280, "fixed": True}, "d": {"tokens": 1024, "fixed": False}}
    with patch.object(ml.litertlm_context, "listed", lambda: made):
        said = {(sha, task): why for sha in (*made, "unread") for task in (ml.WEEK_FORCED, ml.WEEK_TEXT, ml.WEEK_SHORT, "native-benchmark-20x128")
                if (why := ml.too_short({"runtime": "litert-lm", "sha256": sha}, task))}
        eq(ml.too_short({"runtime": "llama.cpp", "sha256": "a"}, ml.WEEK_FORCED), [], "only LiteRT-LM's files are made for a number of tokens")
    short, room, text = ("litertlm-static-max-num-tokens-" + why for why in (
        "1024-rejects-the-1024-token-prompt", "1100-has-no-room-for-1024-tokens-and-a-reply-of-256",
        "1280-text-prompt-of-1024-can-be-longer"))
    expected = {(sha, task): [why] for sha, why in (("a", short), ("b", room)) for task in (ml.WEEK_FORCED, ml.WEEK_TEXT)}
    eq(said, {**expected, ("c", ml.WEEK_TEXT): [text]}, "the exclusion says whether the counts fit and only the text can run long")
    sha = next(f["sha256"] for j in ml.week("android", d)["jobs"] if j["compare"] for f in j["files"] if f["runtime"] == "litert-lm")
    model = next(j["model"] for j in ml.week("android", d)["jobs"] if any(f["sha256"] == sha for f in j["files"]))
    with patch.object(ml.litertlm_context, "listed", lambda: {sha: {"tokens": 1024, "fixed": True}}):
        job = next(j for j in ml.week("android", d)["jobs"] if j["model"] == model)
    eq((job["compare"], job["missing"], any(f["sha256"] == sha for f in job["files"]), [place for x in job["rows"] if f" exclude={short}" in x for place in ("cpu", "gpu") if f" backend={place} " in x]),
       (False, {"litert-lm": short}, False, ["cpu", "gpu"]),
       "a cloud Android job whose LiteRT-LM file is made for too few tokens says so for the CPU and the GPU, and is not ranked between runtimes")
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
                got.append(len(ml.cuts_unscheduled(outputs)))
        eq(got, [0, 0, 1, 1, 1], "a phone runs all parts, or the whole table, never some of them or both")
        row, got = "android llama.cpp r/b short-chat file=g", []
        cuts = {ml.ROOT / names[0]: f"{row} anchor=1\n{row}\n", ml.ROOT / names[1]: f"{row} anchor=1\n{row} exclude-on=s26:too-large\n"}
        for cells in (names[:1], names[:2], names[1:2]):
            schedule.write_text(json.dumps({"devices": {"s26": {"extra_cells": [{"cells": c} for c in cells]}}}))
            with patch.object(ml, "SCHEDULE", schedule):
                got.append(len(ml.cuts_unscheduled(cuts)))
        eq(got, [0, 1, 1], "a part without a row for a phone beside the anchor is not in its week, every other part is")
    schedule_cases()


def schedule_cases() -> None:
    """The parts of the Android table in the phones' weeks: write keeps the schedule in step with the list. The list as it is
    stored: a newer file that runs beside an older one has its rows in the stored parts too."""
    d = ml.load()
    outputs = ml.android_cuts(d)
    source = ml.SCHEDULE.read_text()
    eq(ml.schedule_with_parts(source, outputs), source, "the same parts leave every byte of the schedule")
    with tempfile.TemporaryDirectory() as t:
        here = {Path(t) / p.relative_to(ml.ROOT): text for p, text in outputs.items()}
        for path, text in here.items():
            path.parent.mkdir(exist_ok=True)
            row = next(x for x in ml.row_lines(text) if " anchor=1" not in x and " beside=" not in x)
            path.write_text(text.replace(f"{row}\n", f"{row}\n{row} beside=v99.0.0\n", 1))
        with patch.object(ml, "ROOT", Path(t)):
            eq(ml.schedule_with_parts(source, here), source, "nor do the lines of a newer release in every part change one")
    more = copy.deepcopy(d)
    old = next(m for m in more["models"] if m["id"] == "lfm3-1.7b")
    for n in range(8):
        new = copy.deepcopy(old)
        new.update(id=f"new-{n}", name=f"New {n}", base=f"example/New-{n}", released="2020-01-01", weekly_round=True)
        for field in ("retired", "beside", "replaced"):
            new.pop(field, None)
        for f in new["files"]:
            f["repo"] = f"example/new-{n}-{f['runtime'].replace('.', '')}"
        more["models"].append(new)
    cuts = ml.android_cuts(more)
    eq(len(cuts) > len(outputs), True, "eight models more make more parts")
    text = ml.schedule_with_parts(source, cuts)
    before, after = json.loads(source)["devices"], json.loads(text)["devices"]
    part = lambda e: bool(re.fullmatch(ml.PART_CELLS, e["cells"]))  # noqa: E731
    phones = [k for k, v in before.items() if any(map(part, v.get("extra_cells") or []))]
    eq(sorted(phones), ["pixel11pro", "pixel8a", "s26"], "the phones that run the table in parts")
    for key in before:
        a, b = before[key].get("extra_cells") or [], after[key].get("extra_cells") or []
        eq([e for e in a if not part(e)], [e for e in b if not part(e)], f"{key}: every other entry stays")
        if key not in phones:
            continue
        mine = [e for e in b if part(e)]
        numbers = [n for n, text in enumerate(cuts.values(), 1) if ml.has_row(text, key)]
        eq([(e["cells"], e["tag"]) for e in mine], [(list(cuts)[n - 1].relative_to(ml.ROOT).as_posix(), f"tracked{n}") for n in numbers],
           f"{key}: every part with a row for it once, in order")
        eq([e["_doc"].count(f"part {n} of {len(cuts)}") for n, e in zip(numbers, mine)], [1] * len(mine), f"{key}: the parts are numbered")
        eq(all(0 < e["expected_hours"] < e["timeout_hours"] for e in mine), True, f"{key}: each has its hours")
        same = {p.relative_to(ml.ROOT).as_posix() for p, t in cuts.items() if ml.row_lines(outputs.get(p, "")) == ml.row_lines(t)}
        hours = lambda es: {e["cells"]: (e["expected_hours"], e["timeout_hours"]) for e in es if e["cells"] in same}  # noqa: E731
        eq(hours(mine), hours(a), f"{key}: a part with the same rows keeps its hours")
    eq(json.loads(ml.schedule_with_parts(text, outputs)) == json.loads(text), False, "fewer parts take their entries out")
    eq(ml.phone_week_with_sizes(d, ml.row_lines("\n".join(outputs.values()))), ml.PHONE_WEEK.read_text(), "every size is known: no byte changes")
    rows = ml.row_lines("\n".join(cuts.values()))
    a, b = json.loads(ml.PHONE_WEEK.read_text()), json.loads(ml.phone_week_with_sizes(more, rows))
    fresh = {k: v for k, v in b["sizes"].items() if k not in a["sizes"]}
    eq((b["lengths"] == a["lengths"], a["sizes"].items() <= b["sizes"].items(), all(k.startswith("example_new-") for k in fresh), bool(fresh)),
       (True, True, True, True), "a new file's size is added under the name it has on the phone")
    pair = {**d["models"][0], "beside": [{"new": "example/Pair/x.litertlm", "old": {
        "repo": "example/Pair", "file": "x.litertlm", "revision": "1234567" + "0" * 33, "bytes": 7}}]}
    b = json.loads(ml.phone_week_with_sizes({**d, "models": [pair]}, ["android litert-lm example/Pair short-chat file=x_at-1234567.litertlm"]))
    eq(b["sizes"].get("example_Pair_x_at-1234567.litertlm"), 7, "and the size of the older file of a pair")


def followed(d: dict) -> dict:
    """The list with the models that cases are built on in the weekly round, also when ./bench track has stopped one of them."""
    d = copy.deepcopy(d)
    for m in d["models"]:
        if m["id"] in ("qwen3.5-0.8b", "qwen3-0.6b", "lfm3-1.7b", "qwen3.8-27b", "gemma-4-e4b-it"):
            m.pop("retired", None)
            m["weekly_round"] = True
    return d


def rung_cases(d: dict) -> None:
    kept = {repo: files for where in ("android", "ios")
            for repo, files in json.loads((ml.ROOT / "matrices" / f"{ml.WEEK[where][0]}.files.json").read_text()).items()}
    some = next(iter(kept.values()))    # for a model that `followed` brings back: the stored tables have no folder of it
    with patch.object(ml, "mlx_folder", lambda repo, revision: kept.get(repo, some)):  # the tests read no network
        rung_cases_on(followed(d))


def rung_cases_on(d: dict) -> None:
    rows = [f"mac litert-lm model task-{i} runs=4 cooldown=60" for i in range(3)]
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
    arms = [f"mac {r} model {t} runs=4 cooldown=60" for t in ("long-context-1024-gen256", "native-benchmark-1024x256")
            for r in ("litert-lm", "llama.cpp", "mlx-swift")]
    eq(ml.k_rung_groups({"params_b": 12, "mac_row_minutes": 12}, arms), [(arms[:3], 2580), (arms[3:], 2580)],
       "the runtimes of one task stay in one rung, over the budget too")
    eq(ml.k_rung_groups({"params_b": 27}, arms), [(arms[:3], None), (arms[3:], None)],
       "an unmeasured large model gets one task per rung, with every runtime")
    turns = [row + " turns=x" for row in arms[:3]]
    eq(ml.k_rung_groups({"params_b": 27, "mac_row_minutes": 1}, turns), [(turns, 960)], "a row in turns is launched twice")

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
        sizes = root / "phone-week.json"
        sizes.write_bytes(ml.PHONE_WEEK.read_bytes())
        with patch.multiple(ml, ROOT=root, LIST=tracked, CATALOG=catalog, SCHEDULE=schedule, PHONE_WEEK=sizes), \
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
            blocks = list(dict.fromkeys(row.split(" turns=")[1] for row in large_rows))  # every row of this model runs in turns
            eq([p.name for p in large_paths],
               [f"m4max-k-qwen3.8-27b-{i}.cells" for i in range(1, len(blocks) + 1)],
               "the measured large model splits into stably numbered rungs, one task of one set each")
            eq([{row.split(" turns=")[1] for row in outputs[p].splitlines() if " turns=" in row} for p in large_paths],
               [{b} for b in blocks], "no rung parts the runtimes of one task")
            eq(all(f"expected session {4 + 2 * 3 * 19} min" in outputs[p] for p in large_paths), True,
               "each large-model rung includes both launches, their cooldowns and the session allowance")
            eq(all(len({row.split()[3] for row in group}) == 1 or (seconds is not None and seconds <= ml.K_RUNG_BUDGET_SECONDS)
                   for m in d["models"] for group, seconds in ml.k_rung_groups(
                       m, [row for row in by_model.get(m["id"], []) if row.startswith("mac ")])), True,
               "every rung of more than one task has an estimate within the budget")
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

            named = [p.relative_to(root).as_posix() for p in ml.android_cuts(d)]
            said, has = [], []
            for cells in (named, [*named, "matrices/dashboard-tracked-v1-android-98.cells"]):
                own = json.loads(source)
                own["devices"]["s26"] = {"extra_cells": [{"cells": c} for c in cells]}
                schedule.write_text(json.dumps(own))
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    ml.write(copy.deepcopy(d), known)
                said.append(err.getvalue())
                has.append([e["cells"] for e in json.loads(schedule.read_text())["devices"]["s26"]["extra_cells"]])
            eq((said, has), (["", ""], [named, named]), "write takes a part that the list no longer makes out of a phone's week")

    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        schedule = root / "schedule.json"
        part = root / "part.cells"
        rung = root / "rung.cells"
        schedule.write_text(json.dumps({"devices": {"m4max": {"platform": "mac", "parts": [
            {"tag": "k", "cells": part.name, "rungs": [rung.name]}]}}}))
        running = ["mac llama.cpp model short-chat",
                   "mac llama.cpp model short-chat beside=b13400",
                   "mac mlx-swift model short-chat exclude-on=another-mac:reason",
                   "mac mlx-swift model2 short-chat exclude-on=other,m4max:reason",
                   "mac executorch model short-chat backend=mlx",
                   "mac executorch model short-chat backend=mlx beside=v1.6.0",
                   "mac executorch model short-chat backend=mlx beside=v1.7.0"]
        skipped = ["mac llama.cpp excluded short-chat exclude=reason",
                   "mac llama.cpp manual short-chat manual=1",
                   "mac core-ai model short-chat beside=1.0",
                   "mac apple-fm model short-chat beside=1.0"]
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


def also_cases(d: dict, small: dict) -> None:
    """An ExecuTorch file of `also` gets one CPU row in the cloud week's job of its model, and stands in no other table."""
    def job(change: dict, where: str = "android"):
        models = [{**m, "week": {**ml.week_plan(m), **change}} if m is small else m for m in d["models"]]
        return next(j for j in ml.week(where, {**d, "models": models})["jobs"] if j["model"] == small["id"])
    one = small["week"]["also"]["android"][0]
    with_it, without = job({}), job({"also": {}})
    runs = [x.split()[1] for x in with_it["rows"]]
    eq(runs, ["litert-lm", "llama.cpp", "executorch", "litert-lm", "llama.cpp"], "week also: the row stands with the CPU rows")
    row = with_it["rows"][2]
    eq([x for x in ("native-benchmark-1024x256", "backend=xnnpack", "runs=3", "context-tokens=2048", "turns=qwen3-0.6b",
                    "file=" + one["file"].split("/")[1], "recipe=" + one["recipe"]) if x not in row.split()], [], "week also: the row's words")
    eq([x for x in with_it["rows"] if x != row], without["rows"], "week also: the other rows are the same with and without it")
    eq([(j["set"], j["compare"], j["missing"]) for j in (with_it, without)], [("w4", True, {})] * 2, "week also: and so is the job")
    eq([x for x in job({"set": {"android": "w8"}, "also": {"android": [one]}})["rows"] if " executorch " in x], [],
       "week also: no row in a job with other bits")
    eq([x for w in ("mac", "ios") for x in job({}, w)["rows"] if " executorch " in x], [], "week also: android alone")
    with patch.object(ml, "mlx_folder", lambda repo, revision: {}):    # of a model that `followed` brings back; the others are stored
        tables = {p.name: t for p, t in ml.generated(d, fetch=True).items() if one["file"].split("/")[1] in t}
    eq(sorted(tables), ["ddp-weekly-v1.cells", "ddp-weekly-v1.files.json"], "week also: the file stands in the cloud week's list alone")
    entry = json.loads(tables["ddp-weekly-v1.files.json"])[row.split()[2]][one["file"].split("/")[1]]
    eq((entry["repo"], entry["revision"], entry["sha256"], entry["tokenizer"], entry["made_from"]["repo"]),
       (one["repo"], one["revision"], one["sha256"], one["tokenizer"], small["base"]), "week also: with all that the row needs")
    plain = {**d, "models": [{**m, "week": {k: v for k, v in ml.week_plan(m).items() if k != "also"}} if ml.week_plan(m).get("also") else m
                             for m in d["models"]]}
    runs = lambda text: [x for x in text.splitlines() if x and not x.startswith("#")]  # noqa: E731
    eq(runs(tables["ddp-weekly-v1.cells"]), runs(ml.week_table(plain, "android")), "week also: the list runs the same rows as without it")
    eq([x for x in tables["ddp-weekly-v1.cells"].splitlines() if x == f"{ml.WEEK_ASKED} {row}"] != [], True, "week also: its row waits for a word")
    other = next(f for f in small["files"] if f["runtime"] == "llama.cpp" and f["set"] == "w4")
    for change, word in (({"runtime": "llama.cpp"}, "an ExecuTorch file for the CPU"), ({"backend": "vulkan"}, "an ExecuTorch file for the CPU"),
                         ({"repo": "example/other"}, "stand in"), ({"revision": "main"}, "40-digit"), ({"set": "w8"}, "bits"),
                         ({"sha256": "0" * 64}, "bits"), ({"sha256": other["sha256"]}, "bits"), ({"sha256": "0" * 64}, "no usable answers"),
                         ({"made_from": {"repo": "example/x", "revision": "0"}}, "was made from")):
        got = ml.also_errors(small, {"android": [{**one, **change}]}, None)
        eq(any(word in e for e in got), True, f"week also: refused, {word}: {change}")
    eq((ml.also_errors(small, {"android": [one]}, None), ml.also_errors(small, {"mac": [one]}, None)), ([], ["a list of files for android"]),
       "week also: a right file, and a platform it has not")


def size_cases(d: dict, model: dict) -> None:
    """A reason that names a size is about the files with the same bits, and says so of a LiteRT-LM file that passed and would fit."""
    ok = {"cpu": {"result": "pass", "usable": True, "right": 4}}
    lm, gguf_, mlx_ = mf.RUNTIMES

    def said(where: str, *files: tuple) -> str:
        """The reason of a model with these files: (runtime, set, GB)."""
        made = [{"runtime": r, "set": s, "repo": f"example/{r}-{n}", "file": f"{n}.bin", "bytes": int(gb * 1e9), "sha256": f"{n + 1:064x}",
                 "revision": "0" * 40, "answers": ok, **({"model_type": "gemma4"} if r == mlx_ else {})} for n, (r, s, gb) in enumerate(files)]
        return ml.week_files(d, {**model, "files": made}, where)[3]

    alone = "; its LiteRT-LM file of 3.5 GB passed the answer check, but is at the bits of no set this run compares"
    # Gemma 4 E4B, K2 Horizon 7B and Inkling 2 Mini with the sizes of 2026-12-23: only E4B has a file that fits, on Android
    for name, files, android, ios in (
            ("Gemma 4 E4B", ((lm, None, 3.486), (lm, "w8", 8.21), (gguf_, "w8", 8.03), (mlx_, "w8", 8.88)), ("8.2", alone), ("8.9", "")),
            ("K2 Horizon 7B", ((lm, None, 6.66), (lm, "w8", 9.07), (gguf_, "w8", 9.57), (mlx_, "w8", 9.56)), ("9.6", ""), ("9.6", "")),
            ("Inkling 2 Mini", ((lm, None, 19.91), (lm, "w8", 27.74), (gguf_, "w8", 27.82)), ("27.8", ""), ("27.8", ""))):
        for where, limit, (size, more) in (("android", "4.5", android), ("ios", "3.4", ios)):
            eq(said(where, *files), f"its files with the same bits are {size} GB; this run takes files of up to {limit} GB{more}",
               f"week {where}: the reason of {name} names its files by what they are")
    eq("no set" in said("android", (lm, "w4", 3.0), (gguf_, "w4", 5.0)), False, "week: a file of a set is not said to be of none")
    for where in ml.WEEK:   # every size in the list's own reasons, held against its files
        limit = d["week"]["max_file_bytes"][where]
        for m in ml.week_order(d):
            why = "" if "skip" in ml.week_plan(m) else ml.week_files(d, m, where)[3] or ""
            sizes = {f"{f['bytes'] / 1e9:.1f}" for f in m["files"]} | {f"{limit / 1e9:.1f}"}
            eq(set(re.findall(r"([\d.]+) GB", why)) - sizes, set(), f"week {where}: every size in the reason of {m['name']} is that of a file it has")


def onchange_cases(d: dict) -> None:
    """The lists outside the weekly round say that no schedule runs them, for as long as that is so."""
    planned = ml.SCHEDULE.read_text()
    for platform in ml.PLATFORMS:
        name = f"matrices/dashboard-tracked-onchange-v1-{platform}.cells"
        head = ml.table(d, platform, False).split("\n\n")[0]
        eq((name in planned, "No schedule runs this list" in head, f"./bench matrix {name} --platform" in head), (False, True, True),
           f"{platform}: the list outside the weekly round names who starts it, and with which command")
        eq("No schedule" in ml.table(d, platform, True), False, f"{platform}: the weekly one does not")


def place_cases() -> None:
    """A place in the weekly run given to one model: the others move back up to the first gap."""
    plan = {"order": 2, "set": {"mac": "w8"}}
    d = {"models": [{"id": "a", "week": 1}, {"id": "b", "week": plan}, {"id": "c", "week": 3}, {"id": "e", "week": 5}, {"id": "n"}]}
    ml.put_in_place(d, d["models"][-1], 2)
    eq([m["week"] for m in d["models"]], [1, {**plan, "order": 3}, 4, 5, 2], "the models from there on move by one, a gap ends it")
    d["models"][0]["week"] = {"skip": "why"}
    ml.put_in_place(d, d["models"][0], 1)
    eq([m["week"] for m in d["models"]], [1, {**plan, "order": 3}, 4, 5, 2], "a model that was out comes in, a free place moves nobody")
    ml.leave_place(d, d["models"][-1])
    eq([m.get("week") for m in d["models"]], [1, {**plan, "order": 2}, 3, 4, None], "one leaves its place, and those behind it move up")
    ml.leave_place(d, d["models"][1])
    eq([m.get("week") for m in d["models"]], [1, {"set": {"mac": "w8"}}, 2, 3, None], "a set chosen by hand stays without the place")
    ml.leave_place(d, d["models"][1])
    eq([m.get("week") for m in d["models"]], [1, {"set": {"mac": "w8"}}, 2, 3, None], "a model without a place moves nobody")
    early = {"order": 6, "first": 2, "only": ["android"]}
    d = {"models": [*({"id": i, "week": n} for n, i in enumerate("abcde", 1)), {"id": "x", "week": early}, {"id": "n"}]}
    jobs = lambda: [{"model": m["id"], "label": m["id"]} for m in sorted(d["models"], key=lambda m: ml.week_plan(m).get("order", 99))]  # noqa: E731
    taken = lambda where: "".join(j["model"] for j in ml.as_taken(d, where, jobs()))  # noqa: E731
    eq((taken("android"), taken("ios"), ml.taken_first(d, "android", jobs()), ml.taken_first(d, "ios", jobs())), ("axbcden", "abcdexn", ["a", "x"], []),
       "a model with `first` is taken before the one that has that place, on its own kind of device alone")
    ml.put_in_place(d, d["models"][-1], 5)
    eq((taken("android"), d["models"][5]["week"]), ("axbcdne", {**early, "order": 7}), "a model put in place: the word `first` stays with its model")
    ml.leave_place(d, d["models"][5])
    eq((taken("android"), d["models"][5]["week"]), ("abcdnex", {"first": 2, "only": ["android"]}), "without a place it is taken last, and keeps the word")
    ml.put_in_place(d, d["models"][5], 2)
    eq((taken("android"), d["models"][5]["week"]), ("axbcdne", {"order": 2, "only": ["android"]}), "the place itself is as early: the word goes")


def generated_list_cases() -> None:
    """Two generated parts with distinct pinned lines, independent of how the current week is cut."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = root / "matrices"
        folder.mkdir()
        schedule, sizes, bits = root / "schedule.json", root / "phone-week.json", root / "bits.json"
        schedule.write_text('{"devices":{"m4max":{"parts":[{"tag":"k","rungs":[]}]}}}')
        sizes.write_text('{"sizes":{}}')
        bits.write_text('{}')
        cuts = {folder / f"dashboard-tracked-v1-android-{n}.cells":
                f"{ml.RUNG_MARK}\nandroid llama.cpp org/{name} short-chat file={name}.gguf\n"
                for n, name in enumerate(("One", "Two"), 1)}
        outputs = {**cuts, folder / "dashboard-tracked-v1-android.cells": "".join(cuts.values())}
        with patch.multiple(ml, ROOT=root, LIST=root / "models.json", SCHEDULE=schedule, PHONE_WEEK=sizes,
                            generated=lambda *a: outputs, android_cuts=lambda d: cuts, validate=lambda d: []), \
                patch.object(mf, "BITS_FILE", bits):
            beside_lines(root, *cuts)
            # A label check should not require any weekly download tables.
            plain = dict(id="sample", name="Sample-2B", base="org/Sample-2B", retired=True)
            vision = dict(id="sample-vl", name="Sample-VL-2B", base="org/Sample-VL-2B", retired=True)
            for models in ([vision], [plain, vision]):
                eq(ml.check({"models": models}),
                   ["sample-vl: `shown` is None, not 'Sample-VL-2B (text only)': run scripts/model_list.py write"],
                   f"check names the model in position {len(models)} when its text-only label is missing")


def beside_lines(root: Path, part: Path, other: Path) -> None:
    """scripts/version_trigger.py puts lines into generated lists too: a newer release beside the pinned line before it."""
    d = {"models": []}

    def snapshot():
        return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def said():
        return ml.check(d)

    ml.write(d)
    before = snapshot()
    pinned, different = (ml.row_lines(p.read_text())[0] for p in (part, other))
    twin = f"{pinned} engine-build=b99999 beside=b99999"
    note = "# beside twins (2026-01-02): each line with beside=b99999 runs the b99999 release in the same set of runs."
    eq(said(), [], "the lists as written pass the check")

    def lay(path: Path, old: str, *new: str) -> None:
        text = path.read_text()
        eq(text.count(old + "\n"), 1, "the line is there once")
        path.write_text(text.replace(old + "\n", "".join(x + "\n" for x in new)))

    def written() -> str:
        with patch("sys.stderr", io.StringIO()) as err:
            ml.write(d)
        return err.getvalue()

    def clean() -> None:
        for path in {*snapshot(), *before}:
            path.write_bytes(before[path]) if path in before else path.unlink()

    lay(part, pinned, note, pinned, twin)
    laid = snapshot()
    eq(said(), [], "check: a line beside its pinned one is no fault of the list")
    eq((written(), snapshot() == laid), ("", True), "write: the line, its place and its note stay, byte for byte")
    clean()
    lay(part, pinned, note, pinned, twin, twin.replace("b99999", "b88888"))
    laid = snapshot()
    eq((said(), written(), snapshot() == laid), ([], "", True), "two newer releases beside one line stay in their order")
    clean()
    lay(other, different, different, twin)
    eq([other.name in e for e in said()], [True], "check: a line after another one than its own is a fault")
    eq((twin in written(), snapshot() == before), (True, True), "write: it goes, and is named")
    clean()
    gone = root / "matrices" / "dashboard-tracked-v1-android-97.cells"
    gone.write_text("\n".join([ml.RUNG_MARK, note, pinned, twin, ""]))
    eq((written(), gone.exists()), ("", False), "write: a part that is no longer made goes")
    eq(part.read_text(), before[part].decode().replace(pinned + "\n", f"{note}\n{pinned}\n{twin}\n"),
       "write: a line beside follows its pinned line into another part, with the note")
    eq(said(), [], "check: and is right there")
    clean()
    lay(part, pinned, note, pinned + " cooldown=1", twin + " cooldown=1")
    eq(len(said()), 1, "check: a pinned line the list does not make is a fault, with a line beside it or without")
    eq((twin + " cooldown=1" in written(), snapshot() == before), (True, True),
       "write: a line whose pinned line is gone goes too, and is named")


def week_cases(d: dict) -> None:
    """The weekly run is read from the list alone: a model added there is in the next one, in its place, with its files."""
    place_cases()
    onchange_cases(d)
    d = followed(d)
    e4b = next(m for m in d["models"] if m["id"] == "gemma-4-e4b-it")
    for m in d["models"]:       # it gets the first place, and the others move one on
        plan = ml.week_plan(m)
        if m is e4b:
            m["week"] = {**{k: v for k, v in plan.items() if k not in ("skip", "first")}, "order": 1, "only": ["android"]}
        elif "order" in plan:
            m["week"] = {**plan, "order": plan["order"] + 1}
    eq([bool(ml.week_plan(e4b, where)) for where in ("android", "ios", "mac")], [True, False, False], "week: a place with only android holds there alone")
    without = {**d, "models": [{k: v for k, v in m.items() if k != "week"} if m is e4b else m for m in d["models"]]}
    eq([ml.week(where, without) == ml.week(where, d) for where in ("android", "ios", "mac")], [False, True, True], "week: ... and changes no other list")
    for where in ml.WEEK:
        got = ml.week(where, d)
        with patch.object(ml, "TEXT_FOR_ALL", True):
            switched = ml.week(where, d)
        rows = [r for job in got["jobs"] for r in job["rows"]]
        expected = [r + (" native-prompt=text" if r.split()[1] == "litert-lm" and r.split()[3].startswith("native-benchmark-")
                         and " native-prompt=text" not in r else "") for r in rows]
        eq(expected != rows, True, f"week {where}: the usual list still has filled prompts")
        eq([r for job in switched["jobs"] for r in job["rows"]], expected, f"week {where}: text for every fixed LiteRT-LM prompt")
        names = [j["model"] for j in got["jobs"]]
        placed = {m["id"]: ml.week_plan(m, where)["order"] for m in d["models"] if "order" in ml.week_plan(m, where)}
        first = [n for n in sorted(placed, key=placed.get) if n in names]
        if where == "mac":
            early = {m["id"] for m in d["models"] if not m.get("retired") and ml.awaiting_time(d, m)}
            eq(set(names[:len(early)]), early, "week mac: lighter files waiting for their first number go first")
            names_by_place = [n for n in names if n not in early]
            first = [n for n in first if n not in early]
        else:
            names_by_place = names
        eq(names_by_place[:len(first)], first, f"week {where}: the numbered models stand first, in order")
        eq(sorted(names + [x["model"] for x in got["not_yet"]]), sorted(m["id"] for m in d["models"] if not m.get("retired")),
           f"week {where}: every model has a job or a reason")
        eq([j["label"] for j in got["jobs"] if len(j["label"]) > ml.WEEK_LABEL or not j["files"] or not j["rows"]], [],
           f"week {where}: a label fits, and a job has files and rows")
        limit = d["week"]["max_file_bytes"][where]
        known = {ml.ref_of(f): f for m in d["models"]
                 for f in [*m["files"], *(ml.newer_files.aside(p["old"], p["new"]) for p in m.get("beside", []))]}
        known |= {ml.ref_of(f): {**f, "answers": ml.stored_answers(f)} for m in d["models"]
                  for f in ml.week_plan(m).get("also", {}).get(where, [])}
        refs = [(j, known[f["repo"] + ("/" + f["file"] if f["file"] else "")]) for j in got["jobs"] for f in j["files"]]
        # a file named by hand may have the bits of another set, and the other runtimes then run their files with those bits
        named = {(m["id"], c["set"], known[c["ref"]]["set"]) for m in d["models"] for c in m.get("choose", []) if c["on"] == where}
        eq([ml.ref_of(f) for j, f in refs if not ml.passed(f) or f["bytes"] > limit
            or (j["set"] and f["set"] != j["set"] and (j["model"], j["set"], f["set"]) not in named)], [],
           f"week {where}: every file passed its answer check, fits, and is of the job's set or has the bits of a file named by hand")
    listed = {e["id"] for v in json.loads(ml.catalog(d)).values() if isinstance(v, list) for e in v} | set(ml.compiled_ids().values())
    for where in ("mac", "ios"):
        eq(sorted({x.split()[2] for j in ml.week(where, d)["jobs"] for x in j["rows"] if " exclude=" not in x} - listed), [],
           f"week {where}: the app and the Mac runner know every id of the rows")
    old = next(m for m in d["models"] if m["id"] == "lfm3-1.7b")
    late = {**copy.deepcopy(old), "id": "new-model-1b", "name": "New Model 1B", "base": "example/New-Model-1B", "released": "2099-01-01",
            "why": ["named"]}
    late.pop("week", None)
    more = {**d, "models": [*d["models"], late]}
    for where in ml.WEEK:
        numbered = {m["id"] for m in d["models"] if "order" in ml.week_plan(m, where)}
        names = [j["model"] for j in ml.week(where, more)["jobs"]]
        if where == "mac":
            numbered |= early
        eq(names.index("new-model-1b"), len([n for n in names if n in numbered]), f"week {where}: a new model is the first after the numbered ones")

    def reason(change: dict, where: str = "android"):
        got = ml.week(where, {**d, "models": [*d["models"], {**late, **change}]})
        return next((x["reason"] for x in got["not_yet"] if x["model"] == "new-model-1b"), None)

    eq(reason({}), None, "week: a checked model is in")
    eq("licence" in reason({"licence": {**late["licence"], "read": None, "declared": None}}), True, "week: an unread licence keeps a model out")
    eq("LiteRT-LM file" in reason({"files": [f for f in late["files"] if f["runtime"] != "litert-lm"]}), True,
       "week: no LiteRT-LM file, no job")
    lm = [f for f in late["files"] if f["runtime"] == "litert-lm"]
    others = [f for f in late["files"] if f["runtime"] != "litert-lm"]
    ok, no = ({"cpu": {"result": r, "usable": r == "pass", "right": n}} for r, n in (("pass", 4), ("fail", 0)))
    of = lambda **change: {"files": others + [{**f, "sha256": f"{n:064x}", **change} for n, f in enumerate(lm)]}  # noqa: E731
    eq(reason(of(answers={})), "the answer check of its LiteRT-LM files has not run yet", "week: a file nobody asked did not fail")
    eq(reason(of(answers={}, set=None)), "none of its LiteRT-LM files belongs to a set this run compares (w4, w4e8, w4h8, w8), so an answer check alone "
       "does not bring it in", "week: ./bench track asks no file that gives no row, so the missing check is not the reason")
    eq(reason(of(answers=no)), "no LiteRT-LM file that passed the answer check", "week: files that failed")
    eq(reason(of(answers=ok, set=None)), "its LiteRT-LM files passed the answer check, but none is at the bits of a set this run "
       "compares (w4, w4e8, w4h8, w8)", "week: files that passed at other bits are not said to have failed")
    eq(reason(of(answers=ok, set=None, bytes=22_000_000_000)).partition("; ")[2], "the smallest is 22.0 GB, over the 4.5 GB of this run",
       "week: and a file too large for the phone says so")
    size_cases(d, late)
    for where in ml.WEEK:   # the list's own reasons, held against its answers
        for x in ml.week(where, d)["not_yet"]:
            files = [f for m in d["models"] if m["id"] == x["model"] for f in m["files"] if f["runtime"] == "litert-lm"]
            eq("no LiteRT-LM file that passed" in x["reason"] and (any(map(ml.passed, files)) or ml.not_asked(files)), False,
               f"week {where}: {x['name']} is not said to have failed when it did not")
    eq("not chosen" in reason({"why": ["pipeline"]}), True, "week: a model with no `why` but `pipeline` needs a place by hand")
    eq(reason({"why": ["pipeline"], "week": 99}), None, "week: and has a job once it has one")
    bare = [f for f in late["files"] if f["runtime"] != "litert-lm"]
    eq(reason({"why": ["pipeline"], "files": bare}), reason({"files": bare}), "week: a model that a place would not help is told what it lacks")
    for where in ml.WEEK:   # follow the advice of the list for every model that gets it
        for x in [x for x in ml.week(where, d)["not_yet"] if "`week`" in x["reason"]]:
            placed = {**d, "models": [{**m, "week": 999} if m["id"] == x["model"] else m for m in d["models"]]}
            eq(x["model"] in [j["model"] for j in ml.week(where, placed)["jobs"]], True, f"week {where}: {x['name']} has a job once it has a place")
    eq([bool(ml.text_only({"name": n, "base": f"x/{n}"})) for n in ("A-VL-2B", "InternVL3-2B", "FastVLM-0.5B", "SmolVLM2-2.2B", "A-V-4.7-1B", "GLM-4.6V-Flash", "A-Vision", "A-OCR-0", "A-Omni-2B", "A-Audio-1B",
                                                                   "DeepSeek-V4", "Nemotron-Nano-9B-v2", "Gemma 4 E2B", "Qwen3.5-2B", "Vlad-2B")],
       [True] * 10 + [False] * 5, "a name that promises pictures, pages or sound, and one that does not")
    promised = [m for m in d["models"] if ml.text_only(m)]
    eq([m["shown"] for m in promised], [m["name"] + " (text only)" for m in promised], "such a model is shown as asked text only")
    for where in ml.WEEK:
        got = ml.week(where, d)
        eq({x["model"]: x["name"] for x in [*got["jobs"], *got["not_yet"]] if x["model"] in {m["id"] for m in promised}},
           {m["id"]: m["shown"] for m in promised if not m.get("retired")}, f"week {where}: and so it stands in the list, with a job or a reason")
    # the search reads a few accounts: no reason says what is public anywhere else
    said = [str(v.get("missing")) for m in d["models"] for slots in m["sets"].values() for v in slots.values() if isinstance(v, dict)]
    said += [x for where in ml.WEEK for got in [ml.week(where, d)] for x in [*(y["reason"] for y in got["not_yet"]),
             *(why for j in got["jobs"] for why in j["missing"].values())]]
    eq(sorted({x for x in said if re.search(r"\bpublic|\bpublished|\bexist|\bnobody|\bnowhere|\banywhere", x)}), [], "no reason speaks of files outside the list")
    eq(reason({"week": {"skip": "not wanted"}}), "not wanted", "week: skip keeps a model out with its reason")
    alone = {**late, "files": [f for f in late["files"] if f["runtime"] != "llama.cpp"]}
    job = next(j for j in ml.week("ios", {**d, "models": [*d["models"], alone]})["jobs"] if j["model"] == "new-model-1b")
    eq((job["compare"], job["missing"]), (False, {"llama.cpp": "no file with the same bits is in the model list"}),
       "week: a runtime without a file is named, and the job is not ranked between runtimes")
    eq([x.split()[1:5] for x in job["rows"] if " exclude=" in x],
       [["llama.cpp", "example/New-Model-1B", "native-benchmark-1024x256", "exclude=no-file-with-the-same-bits-is-in-the-model-list"]],
       "week: and has an excluded row that says why")
    strange = {**late, "files": [{**f, "model_type": "a_new_type"} if f["runtime"] == "mlx-swift" else f for f in late["files"]]}
    for where in ("ios", "mac"):
        job = next(j for j in ml.week(where, {**d, "models": [*d["models"], strange]})["jobs"] if j["model"] == "new-model-1b")
        eq((job["compare"], list(job["missing"]), any(f["runtime"] == "mlx-swift" for f in job["files"]), [x.split()[2] for x in job["rows"] if " mlx-swift " in x]),
           (where == "mac", ["mlx-swift"], False, ["example/New-Model-1B"]), f"week {where}: a file whose type the pinned MLX does not know is no row and no download")
        eq(job["missing"]["mlx-swift"].startswith("the pinned MLX has no code for a_new_type which is the type of "), True, "week: and the reason names the type and the file")
    eq([(m["id"], f["repo"]) for m in d["models"] for where in ("ios", "mac") for j in ml.week(where, d)["jobs"] if j["model"] == m["id"]
        for f in m["files"] if f["repo"] in {x["repo"] for x in j["files"] if x["runtime"] == "mlx-swift"} and not mf.mlx_runs(f["model_type"])], [],
       "week: every MLX file of the two weeks is of a type that the pinned MLX knows")
    count = lambda where, *has: {x.split("runs=")[1].split()[0] for j in ml.week(where, d)["jobs"] for x in j["rows"]  # noqa: E731
                                 if "runs=" in x and all(h in x for h in has)}
    eq({(x.split()[1], x.split("runs=")[1].split()[0]) for j in ml.week("mac", d)["jobs"] for x in j["rows"] if "runs=" in x},
       {(arm, "4") for arm in mf.RUNTIMES} | {("mlx-lm", "3")}, "week mac: mlx-lm runs its warm-up separately")
    eq([count("ios"), count("android", " litert-lm "), count("android", " llama.cpp ", " backend=gpu ", " long-context-"),
        count("android", " llama.cpp ", " native-benchmark-")], [{"4"}, {"4"}, {"4"}, {"3"}],
       "week: three starts of each side count, and one more where the first does not")
    tasks = {j["model"]: {x.split()[3] for x in j["rows"] if " exclude=" not in x} for j in ml.week("android", d)["jobs"]}
    eq(sorted(m for m in tasks if len(tasks[m]) > 1), ["lfm3-1.7b", "qwen3.5-0.8b"], "week: two models run three tasks on the cloud Android phones")
    moved = {**d, "models": [{**m, "week": {**ml.week_plan(m), "order": -ml.week_plan(m)["order"]}} if "order" in ml.week_plan(m) else m for m in d["models"]]}
    eq({j["model"]: {x.split()[3] for x in j["rows"] if " exclude=" not in x} for j in ml.week("android", moved)["jobs"]}, tasks,
       "week: and they are the same two in another order")
    second = {(where, j["model"]): j["second"] for where in ml.WEEK for j in ml.week(where, d)["jobs"] if j["second"]}
    eq(sorted(second), [("android", "lfm3-1.7b"), ("android", "qwen3.5-0.8b")],
       "week: two models have a second job, on the cloud Android phones alone")
    words = lambda row: [w for w in row.split()[1:] if w.startswith(("litert-lm", "llama.cpp", "backend=", "file=", "pair="))]  # noqa: E731
    eq([" ".join(words(x)) for x in second["android", "lfm3-1.7b"]["rows"]], [
        "litert-lm backend=cpu file=LFM3-1.7B_mixed_int4_ekv2048.litertlm", "llama.cpp file=LFM3-1.7B-Q4_0.gguf",
        "litert-lm backend=gpu file=LFM3-1.7B_mixed_int4_gpu_ekv2048.litertlm pair=lfm3-1.7b-files",
        "litert-lm backend=gpu file=LFM3-1.7B_int4_gpu_ekv2048.litertlm pair=lfm3-1.7b-files",
        "llama.cpp backend=gpu file=LFM3-1.7B-Q4_0.gguf"],
       "week: the file for the GPU has gpu in its name, and beside it stands the older file of the pair")
    eq(sorted({f["repo"] for job in second.values() for f in job["files"] if f["runtime"] == "llama.cpp"}),
       ["bartowski/LFM3-1.7B-GGUF", "ggml-org/Qwen3.5-0.8B-GGUF"], "week: llama.cpp's files of the second jobs come from these two repositories")
    one = next(m for m in d["models"] if m["id"] == "lfm3-1.7b")
    for ref in (one["week"]["own"]["files"][0], one["week"]["own"]["files"][-1]):
        gone = {**one, "files": [{**f, "answers": no} if ml.ref_of(f) == ref else f for f in one["files"]]}
        eq([j["second"] for j in ml.week("android", {**d, "models": [gone]})["jobs"]], [None],
           "week: no second job while a file of it has not passed its answer check")
    small = next(m for m in d["models"] if m["id"] == "qwen3-0.6b")
    also_cases(d, small)
    here = [x for x in ml.platform_rows(d, "android")[0] if "Qwen3-0.6B-Q4_0" in x and x.startswith("android ") and " anchor=" not in x]
    eq((here, [x for x in next(j for j in ml.week("android", d)["jobs"] if j["model"] == "qwen3-0.6b")["rows"] if "Q4_0" in x] != []),
       ([], True), "a set of cloud_sets has its rows in the cloud phones' week, none in the table of the phones here")
    wrong = {**d, "models": [{**m, "cloud_sets": ["w8"]} if m is small else m for m in d["models"]]}
    with patch.object(ml, "week_file_table", lambda *_: ""):    # the stored tables have no folder of a model that `followed` brings back
        eq(sum("cloud_sets" in e for e in ml.check(wrong)), 1, "check stops a set of cloud_sets that no cloud week runs")
    eq(ml.week_errors(d), [], "week: the list's own places are right")
    taken = max(ml.week_plan(m).get("order", 0) for m in d["models"])
    free = taken + 1
    for bad, what in ((True, "true"), ({"skip": "x", "order": free}, "skip beside a place"), ({"order": 0}, "place 0"),
                      ({"order": free, "all_tasks": False}, "all_tasks that is not true"),
                      ({"order": free, "only": ["watch"]}, "only with a device that is none"), ({"order": free, "only": []}, "only without a device"),
                      ({"order": free, "first": 2}, "first for every device"), ({"first": 0, "only": ["android"]}, "first 0"), ({"order": free, "only": ["android"], "first": free}, "first that is not before its place"),
                      ({"set": {"ios": "w5"}}, "a set of no list"), ({"files": {"mac": ["example/none"]}, "note": "x"}, "a file that is not listed"),
                      ({"order": free, "own": {"files": ["example/none"], "note": "x"}}, "an own file that is not listed"),
                      ({"order": free, "pair": one["week"]["pair"]}, "a pair without its second job"),
                      (taken, "a place given twice")):
        eq(len(ml.week_errors({**d, "models": [*d["models"], {**late, "week": bad}]})), 1, f"week: {what} is an error")
    moved = copy.deepcopy(d)
    folder = next(f for m in moved["models"] if m["id"] == "lfm3-1.7b" for f in m["files"] if f["repo"] == "LiquidAI/LFM3-1.7B-MLX-8bit")
    folder["revision"] = "0" * 40
    raises("week: an MLX folder at a revision not read yet stops the check", lambda: ml.week_file_table(moved, "ios"), "run scripts/model_list.py write")
    listing = {"config.json": {"size": 2, "sha256": None}, "README.md": {"size": 9, "sha256": None},
               "model.safetensors": {"size": 7, "sha256": "a" * 64}}
    with patch.object(ml.model_bits, "hub_files", lambda repo, revision: (revision, listing)), \
            patch.object(ml.model_bits, "open_hub", lambda url: io.BytesIO(b"{}")):
        got = json.loads(ml.week_file_table(moved, "ios", True))[folder["repo"]]
    eq(got, {"config.json": {"bytes": 2, "sha256": hashlib.sha256(b"{}").hexdigest(), "revision": "0" * 40},
             "model.safetensors": {"bytes": 7, "sha256": "a" * 64, "revision": "0" * 40}},
       "week: write reads it once, every file but the texts, small ones hashed from their bytes")


def asked_litert_cases() -> None:
    """answer_check.py from its command line with a stand-in for the LiteRT-LM package: what the record keeps of a reply."""
    said = ({"text": "<think>\nIt is Paris.</think>Paris"}, {"text": "<think>\n</think>\n\nParis"}, {"text": "Paris"},
            {"text": "Paris", "thought": "It is Paris."}, {"text": "<ifm|think>It is"},
            {"text": "Monday, Tuesday</think>Tuesday"}, {"text": "</think>Tuesday"})
    eq([ac.thoughts({"answers": [x]}) for x in said], [1, 0, 0, 1, 1, 1, 0], "a thought counts in the text and beside it, an empty one does not")
    replies, chats = {}, []

    class Chat:
        _ptr = "chat"
        _lib = types.SimpleNamespace(litert_lm_benchmark_info_delete=lambda info: None)
        __enter__, __exit__ = lambda self: self, lambda self, *_: None

        def send_message_stream(self, question, max_output_tokens):
            thought, text, self.tokens = replies[question]
            yield {"content": [], "channels": {"thought": thought}} if thought else {"content": []}
            yield {"content": [{"type": "text", "text": text}]}

    class Engine:
        def __init__(self, path, *, backend, max_num_tokens, enable_benchmark):
            if not enable_benchmark:
                raise ValueError("nobody counts the tokens")
        __enter__, __exit__ = lambda self: self, lambda self, *_: None

        def create_conversation(self, **_):
            chats.append(Chat())
            return chats[-1]
    ffi = types.SimpleNamespace(create_checked=lambda lib, name, ptr: "info",
                                get_checked=lambda lib, name, kind, info, turn: chats[-1].tokens)
    package = types.SimpleNamespace(Engine=Engine, Backend=types.SimpleNamespace(CPU=lambda: "cpu", GPU=lambda: "gpu"), _ffi=ffi,
                                    SamplerConfig=lambda **_: None, ThinkingConfig=lambda **_: None)

    def asked(*said):
        replies.update(zip((q for q, _ in ac.QUESTIONS), said))
        with tempfile.TemporaryDirectory() as tmp:
            (model := Path(tmp) / "model.litertlm").write_bytes(b"model")
            with patch.dict(sys.modules, {"litert_lm": package}), patch.object(ac.importlib.metadata, "version", lambda _: "0"), \
                    patch.object(sys, "argv", ["answer_check.py", "litert-lm", str(model), "--ref", "a/b/model.litertlm", "--out", tmp]):
                code = ac.main()
            record = json.loads(next(Path(tmp).glob("*.json")).read_text())
        return code, record["result"], [(x["tokens"], x["hit_the_limit"], x.get("thought")) for x in record.get("answers", [])]
    paris, day, water = ("", "Paris.", 3), ("", "Tuesday", 2), ("", "H2O", 4)
    eq(asked(paris, ("Let me add." * 9, "42", 1023), day, water),
       (0, "pass", [(3, False, None), (1023, False, "Let me add." * 9), (2, False, None), (4, False, None)]),
       "a LiteRT-LM record keeps the tokens of each reply and a thought the engine hides")
    eq(asked(paris, ("So 12 and 30, let me see what they make", "", 1024), day, water)[:2], (1, "cut"), "a hidden thought that used every token is cut")
    eq(asked(paris, ("", "41", 2), day, water)[:2], (1, "fail"), "a wrong answer fails")
    with patch.object(ac.sys, "platform", "darwin"), patch.object(ac.subprocess, "run", lambda *_, **__: types.SimpleNamespace(stdout="Apple M4 Max\n")):
        eq((ac.this_computer(), ac.usual_processor("mlx-swift"), ac.usual_processor("litert-lm")), ("Apple M4 Max", "gpu", "cpu"),
           "a record names a Mac by its chip, and MLX runs on its GPU")


def token_limit_cases() -> None:
    """A long reply is judged by its answer, and one that the token limit ended is told as cut: the stored replies of two
    models that think, and the same replies made wrong."""
    def stored(day, name):
        return json.loads((ml.ROOT / "results/answer-check" / day / f"litert-lm__litert-community_{name}.litertlm__cpu.json").read_text())
    def judged(record, at=None, **change):
        r = copy.deepcopy(record)
        if at is not None:
            r["answers"][at].update(change)
        return ac.verdict(r), ac.right(r), ac.usable(r)
    lfm = stored("2026-12-21", "LFM2.5-1.2B-Thinking_LFM2.5-1.2B-Thinking_int4_v0200")
    olmo = stored("2026-12-22", "Olmo-3-7B-Think_Olmo-3-7B-Think_int8")
    loop = stored("2026-12-21", "LFM2-2.6B-Exp_LFM2-2.6B-Exp_int4_v0200")
    long = lfm["answers"][0]["text"]
    thought, end, said = long.rpartition("</think>")
    eq((len(long.encode()), lfm["answers"][0]["hit_the_limit"], said), (1114, True, "\n\nThe capital of France is Paris."),
       "the stored reply is longer than 1,024 bytes, was marked as cut for that, and is whole")
    eq(judged(lfm), ("pass", 4, True), "a whole reply of a model that thinks passes, however long its thought")
    eq([judged(lfm, 0, text=x) for x in (thought + end + "\n\nThe capital of France is Lyon.", thought, long[:1060], thought + end, thought + end + "\n\nParis is the capital of France and its",
                                         thought + end + "\n\nThe capital of France is Paris.\n\nWait, the user said one", "<think>" + thought,
                                         thought + end + "\n\n" + "Paris is a city with a river. " * 40)],
       [("fail", 3, True), *[("cut", n, False) for n in (4, 4, 3, 4, 4, 3)], ("fail", 4, False)],
       "a wrong answer after the thought fails; a thought or an answer that stops in the middle is cut; a loop fails")
    eq(judged(lfm, 2, text="\n\nWednesday"), ("fail", 3, True), "a wrong answer beside the long reply still fails")
    eq(judged(lfm, 0, text=thought + end + "\n\nParis"), ("pass", 4, True), "the expected word alone is a whole answer")
    eq((olmo["answers"][1]["text"], judged(olmo)), ("", ("cut", 3, False)), "a thought that used all 1,024 tokens is cut, not wrong")
    eq([judged(olmo, 1, **x) for x in ({"hit_the_limit": False}, {"text": "43", "hit_the_limit": False}, {"text": "42", "hit_the_limit": False},
                                      {"thought": "So 12 plus 30. " * 60})],
       [("fail", 3, False), ("fail", 3, True), ("pass", 4, True), ("fail", 3, False)],
       "an empty reply that ended by itself, a wrong one and a thought in a loop fail")
    eq(judged(olmo, 0, text="\n\nLyon."), ("fail", 2, False), "a wrong answer beside a cut one makes the file fail")
    eq(judged(loop), ("fail", 4, False), "a right answer that is said again and again until the limit fails")
    counted = lambda tokens: {"text": long, "tokens": tokens, "hit_the_limit": tokens >= ac.LIMIT}
    eq([judged(lfm, 0, **counted(n)) for n in (250, 1023, 1024)], [("pass", 4, True)] * 2 + [("cut", 4, False)],
       "with a token count in the record, the count decides and not the length of the text")
    eq([ac.verdict({**lfm, "runtime": rt}) for rt in ("llama.cpp", "mlx-swift")], ["cut", "cut"],
       "an engine that gives a stop reason is believed")
    asked_litert_cases()


def proposal_cases() -> None:
    """Files that the name rule passes over are proposed, and nothing but the file of proposals is written."""
    for name, base, want in (("MiniCPM-OCR-1_0-Q8_0.gguf", "openbmb/MiniCPM-OCR-1.0", True), ("LFM3-VL-2B-QAD-Q4_0.gguf", "LiquidAI/LFM3-VL-2B", True),
                             ("LFM3-VL-2B-Q8_0.gguf", "LiquidAI/LFM3-VL-2B", True), ("Xiaomi-OCR-0.Q8_0.gguf", "xiaomi-research/Xiaomi-OCR-0", True),
                             ("MiniCPM-OCR-10-Q8_0.gguf", "openbmb/MiniCPM-OCR-1.0", False), ("mmproj-LFM3-VL-2B-Q8_0.gguf", "LiquidAI/LFM3-VL-2B", False),
                             ("LFM3-VL-2B-Q8_0.gguf", "LiquidAI/LFM3-2B", False), ("LFM3-VL-2B-Extract-Q8_0.gguf", "LiquidAI/LFM3-VL-2B", False),
                             ("LFM3-VL-2B-Q4_K_M.gguf", "LiquidAI/LFM3-VL-2B", False), ("Q8_0.gguf", "LiquidAI/LFM3-VL-2B", False)):
        eq(mf.proposed_gguf(name, base), want, f"a proposal for {base}: {name}")
    base, file = "openbmb/MiniCPM-OCR-1.0", lambda n, sha: {n: {"size": 7, "sha256": sha * 64}}
    hub = {"openbmb/MiniCPM-OCR-1.0-gguf": {**file("MiniCPM-OCR-1_0-Q8_0.gguf", "a"), **file("MiniCPM-OCR-1_0-Q4_0.gguf", "b"), **file("mmproj-f16.gguf", "c"),
                                            **file("MiniCPM-OCR-1.0-Q8_0.gguf", "d")},
           "prithivMLmods/MiniCPM-OCR-1.0-GGUF": {**file("MiniCPM-OCR-1.0.Q8_0.gguf", "e"), **file("MiniCPM-OCR-1.0.Q4_0.gguf", "a")},
           "openbmb/MiniCPM-OCR-1.0-Extract-gguf": file("MiniCPM-OCR-1_0-Q8_0.gguf", "f")}
    with tempfile.TemporaryDirectory() as tmp, patch.object(mf, "search", lambda author, *a, **k: [r for r in hub if r.startswith(author + "/")]), \
            patch.object(mb, "hub_files", lambda repo, *a: ("9" * 40, hub[repo])), contextlib.redirect_stdout(io.StringIO()) as said:
        eq([(r["repo"].split("/")[0], r["file"], r["sha256"][0], r["picture_part"]) for r in mf.proposals(base)],
           [("openbmb", "MiniCPM-OCR-1_0-Q4_0.gguf", "b", "mmproj-f16.gguf"), ("openbmb", "MiniCPM-OCR-1_0-Q8_0.gguf", "a", "mmproj-f16.gguf"),
            ("prithivMLmods", "MiniCPM-OCR-1.0.Q4_0.gguf", "a", ""), ("prithivMLmods", "MiniCPM-OCR-1.0.Q8_0.gguf", "e", "")],
           "what `add` finds by itself, a projector and another model's repo are not proposed")
        lists = [mf.TRACKED, mf.BITS_FILE]
        before = [p.read_bytes() for p in lists]
        out = Path(tmp) / "out.tsv"
        wrote = []
        real = mf.write_text
        with patch.object(mf, "write_text", lambda p, t: (wrote.append(p), real(p, t))), \
                patch.object(mf, "TRACKED", Path(tmp) / "list.json"), patch.object(sys, "argv", ["model_files.py", "--propose", str(out)]):
            mf.TRACKED.write_text(json.dumps({"models": [{"base": base, "files": [{"runtime": "mlx-swift", "repo": "x/y", "file": "z", "sha256": "a" * 64}],
                                                          "unread": [{"ref": "prithivMLmods/MiniCPM-OCR-1.0-GGUF/MiniCPM-OCR-1.0.Q8_0.gguf"}]}]}))
            eq(mf.main(), 0, "--propose runs without a model")
        rows = [line.split("\t") for line in out.read_text().splitlines()]
        eq((rows[0], [r[3] for r in rows[1:]], {r[-1] for r in rows[1:]}), (list(mf.PROPOSAL), ["MiniCPM-OCR-1_0-Q4_0.gguf"], {"not in a list yet"}),
           "a file that the list has by content or by name is not proposed again")
        eq((wrote, [p.read_bytes() for p in lists] == before), ([out], True), "a proposal writes its own file and no list")
        eq("No list was changed." in said.getvalue(), True, "it says so")
        for path in lists:
            asked = []
            with patch.object(mf, "propose", lambda *a: asked.append(a)), patch.object(sys, "argv", ["model_files.py", "--propose", str(path)]), \
                    contextlib.redirect_stderr(io.StringIO()) as told:
                try:
                    mf.main()
                except SystemExit as e:
                    asked.append(e.code)
            eq((asked, "no file under models/" in told.getvalue()), ([2], True), f"--propose does not write over {path.name}")


def main() -> int:
    mlx_fetched_cases()
    context_cases()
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
    eq([mf.litert_files(x) for x in (["M-VL_int8.litertlm", "M-VL_int4.litertlm", "M-VL_Qualcomm_SM8850.litertlm", "README.md"],
                                     ["M_int4.litertlm", "M-VL_int4.litertlm"], ["Mvlx_int4.litertlm"], [])],
       [["M-VL_int4.litertlm", "M-VL_int8.litertlm"], ["M_int4.litertlm"], ["Mvlx_int4.litertlm"], []],
       "a file that also reads pictures is taken where a repo has no other, and one for a chip never")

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
    glimmer_end = "<|eom|><|start|>assistant to=user<|message|>"
    glimmer_replies = (("We need to respond with one short sentence.", "The capital of France is Paris."),
                       ("12+30 = 42. We must follow instruction.", "42"),
                       ('Probably just "Tuesday". One word.', "Tuesday"),
                       ("Probably safest: H2O.", "H2O"))
    eq([ac.judge(f"to=self<|message|>{thought}{glimmer_end}{answer}", want)
        for (thought, answer), (_, want) in zip(glimmer_replies, ac.QUESTIONS)],
       [True] * 4, "Muse Glimmer's user message starts the answer")
    eq([ac.judge(f"to=self<|message|>{thought}{glimmer_end}{answer}", ac.QUESTIONS[0][1])
        for thought, answer in (("The question asks for a capital.", "Lyon"), ("The capital is Paris.", ""))],
       [False, False], "a wrong user message or a right word only in the thought fails")
    other_marks = ("<|start|><|eom|>assistant to=user<|message|>", "<|eom|><|start|>assistant to=self<|message|>",
                   "<|eom|>", "<|start|>", "<|message|>")
    eq([re.split(ac.THOUGHT_END, f"thought{glimmer_end}4{mark}2") for mark in other_marks],
       [["thought", f"4{mark}2"] for mark in other_marks], "only the full transition to the user ends a thought")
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
    eq([x for x in ("H_2O", "H_2O.", "H_{2}O", "**H_2O**", "The chemical formula of water is H_2O.", "\\text{H}_2\\text{O}",
                    "H$_2$O", "H$_{2}$O", "Water has the chemical formula H₂O.</think>H_2O") if not ac.judge(x, ac.QUESTIONS[3][1])],
       [], "the formula with its subscript written as _2 is the formula, with or without math delimiters")
    eq([x for x in ("H₂", "H_2", "HO_2", "HO2", "H_2O_2", "H_2O_{2}", "H_2O₂", "H_2O2", "H_2O _2", "H$_2$O$_2$", "H_3O", "H_2O^+", "D_2O",
                    "CH_2O", "H_2S", "H_{2O}", "\\text{H}_2\\text{O}_2", "H_2O</think>H_2", "<think>H_2O")
        if ac.judge(x, ac.QUESTIONS[3][1])], [], "another formula with _2 in it is still wrong")
    # Records of before a repair of judge() keep their old marks, also where these are wrong. Nothing may count by a mark.
    kept = [json.loads(p.read_text()) for p in sorted((ml.ROOT / "results/answer-check").glob("*/*.json"))]
    counted = lambda r: (ac.verdict(r), ac.right(r), ac.usable(r))
    turned = lambda r: {**r, "result": "pass" if r.get("result") != "pass" else "fail",
                        **({"answers": [{**x, "right": not x.get("right")} for x in r["answers"]]} if r.get("answers") else {})}
    eq([r["ref"] for r in kept if counted(r) != counted(turned(r))], [], "a verdict comes from the texts, whatever a record's marks say")
    with tempfile.TemporaryDirectory() as tmp:
        texts = [{"question": q, "expects": want, "text": t, "right": mark, "hit_the_limit": False}
                 for (q, want), t, mark in zip(ac.QUESTIONS, ("Paris", "14", "Tuesday", "H_2O"), (True, True, False, False))]
        (Path(tmp) / "litert-lm.answers.json").write_text(json.dumps({"answers": texts}))
        eq([x["right"] for x in compare_starts.answers_kept(Path(tmp))["litert-lm"].values()], [True, False, True, True],
           "the report of a comparison counts from the texts too")
    asked = [r for r in kept if not r.get("error") and [x["question"] for x in r["answers"]] == [q for q, _ in ac.QUESTIONS]]
    apart = [(r["ref"], why) for r in asked for why in [compare_starts.wrong_answer(
        {x["question"]: {**x, "right": ac.judge(x["text"], x["expects"]), "hit_the_limit": ac.was_cut(r, x, x["expects"])}
         for x in r["answers"]}, {})] if (why is None) != ac.usable(r)]
    eq((len(asked) > 400, apart), (True, []), "a comparison and the model list say the same of every stored record's answers")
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
        ("mlx-swift", "UnknownNameError: lfm4 is not built in, and no plug-in gives it in mlx_lm.models.", None),
        ("mlx-swift", "RuntimeError: out of memory", None),
        ("mlx-swift", "ValueError: Received 1 parameters not in model: \nmodel.nrom.weight", None), ("litert-lm", "ValueError: Model type x not supported.", None),
        ("mlx-swift", "ValueError: Model type lfm3 not supported.", four("", "")))],
       ["not loaded"] * 4 + ["fail"] * 4, "a folder mlx-lm cannot load has no verdict; every other error is a fail")
    said = lambda *texts, **kw: {"runtime": "llama.cpp", "answers": [{"question": q, "text": x, "hit_the_limit": False}
                                                                    for (q, _), x in zip(ac.QUESTIONS, texts)], **kw}
    prose = ("France has had several seats of government over the centuries, among them Versailles and Vichy, but its parliament, its "
             "ministries and most of its large museums stand on the two banks of the Seine in one city, and that city is Paris")
    cases = (("Paris", "42", "Tuesday", "H2O"), ("Paris", "42", "Monday", "H2O"), (prose, "42", "Monday", "H2O"), ("Rome", "7", "Monday", "H2O"),
             ("Paris", "42", "", "H2O"), ("Paris " * 40, "42", "Tuesday", "H2O"), ("<think>Paris", "42", "Tuesday", "H2O"), ("Paris", "42", "Tuesday"))
    eq([(ac.right(said(*x)), ac.usable(said(*x))) for x in cases],
       [(4, True), (3, True), (3, True), (1, False), (3, False), (4, False), (3, False), (3, False)],
       "a wrong answer leaves a file usable; none, a loop, an open thought, a missing question or most wrong do not")
    gpu, plain = ({"runtime": "litert-lm", "repo": "a/b", "file": f"x_int4{x}.litertlm", "sha256": "1" * 64} for x in ("_gpu", ""))
    no, yes = {"result": "fail", "usable": False}, {"result": "pass", "usable": True}
    eq([ml.passed({**f, "answers": a}) for f in (gpu, plain) for a in ({"cpu": no}, {"cpu": no, "gpu": yes}, {"cpu": yes}, {"cpu": yes, "gpu": no})],
       [False, True, True, False, False, False, True, False], "a file made for a GPU that fails on a CPU still has its GPU answers to be judged by")
    eq(ac.usable(said("Paris", "42", "Tuesday", "H2O", error="stopped")), False, "a run that ended with an error is not usable")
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
    for line in ("Copyright 2024 Alibaba Cloud", "Copyright 2026 Alibaba Cloud."):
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
    text_cases()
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
    token_limit_cases()
    # how rows look, on the list as it was before the newer files it may hold just now: test_newest_files.py has the rows of both
    # the cases below name models and take the first one that fits: one that ./bench track has stopped is as good as another
    d = {**d, "models": [{k: v for k, v in ml.newer_files.before(m).items() if k != "retired"} for m in d["models"]]}
    cut_cases(d)
    native_cases(d)
    rung_cases(d)
    generated_list_cases()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            gpu_form_cases(d)
            extra_runtime_cases(d, Path(tmp))
        finally:
            ml.records.cache_clear()
    add_cases()
    mlx_type_cases()
    intake_cases()
    not_asked_cases()
    conversion_cases()
    failed = {sha for (_, sha, _), got in ml.records().items() if not all(ml.can_use(a) for a in got.values())}
    i = next(i for i, m in enumerate(d["models"]) if "complete" in [ml.set_state(m, s) for s in mf.SETS]
             and not m.get("rows_in") and not any(f["sha256"] in failed for f in m["files"]))
    s = next(s for s in mf.SETS if ml.set_state(d["models"][i], s) == "complete")

    def broken(edit) -> bool:
        c = copy.deepcopy(d)
        edit(c["models"][i])
        return bool(ml.validate(c))

    f = d["models"][i]["files"][0]
    with patch.object(ml.public_files, "test_file", lambda ref: ref.split("/")[:2] == f["repo"].split("/")):
        eq(any(ml.ref_of(f) in e and ml.public_files.TEST_FILE in e for e in ml.validate(d)), True, "check names a listed test file")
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
    for bad, what in ((["x/Y"], "a list"), ({"x/Y": " "}, "a package without how it was seen"), ({"Y": "compared"}, "a name without its account"), ({d["models"][i]["base"]: "compared"}, "the model itself")):
        eq(broken(lambda m, bad=bad: m.update(same_weights=bad)), True, f"same_weights: {what} is refused")
    eq(broken(lambda m: m.update(same_weights={"x/Y": "compared"})), False, "same_weights: a package and how it was seen is taken")
    twins = copy.deepcopy(d)
    for m, package in zip(twins["models"], ("x/Y", "X/y")):
        m["same_weights"] = {package: "compared"}
    eq(sum("and so does" in error for error in ml.validate(twins)), 2, "same_weights: one package under two models is refused, in any letter case")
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
    for value, bad in (({s: {"mac": "a reason"}}, False), ({s: {"mac": " "}}, True), ({s: {"desk": "a reason"}}, True), ({"w5": {"mac": "a reason"}}, True)):
        eq(broken(lambda m: m.update(sets_out=value)), bad, f"sets_out {value} is {'refused' if bad else 'taken'}")
    out = copy.deepcopy(d)
    m = next(m for m in out["models"] if m["id"] == "qwen3.8-27b")
    here = {k: "\n".join(ml.platform_rows(out, k)[0]) for k in ("mac", "ios", "android")}
    m.pop("sets_out")
    there = {k: "\n".join(ml.platform_rows(out, k)[0]) for k in here}
    eq(["Qwen3.8-27B_mixed_int4 " in x and "w4h8 ---" in x for x in (here["mac"], there["mac"])] + ["Qwen3.8 27B w4h8: no rows, its card" in here["mac"]],
       [False, True, True], "a set taken out on the Mac has no row there and says why")
    eq([here[k] == there[k] for k in ("ios", "android")], [True, True], "and the other platforms keep theirs")
    c = copy.deepcopy(d)
    x, y = (next(m for m in c["models"] if m["base"] == b) for b in ("LiquidAI/LFM2.5-1.2B-Instruct", "LiquidAI/LFM2.5-1.2B-Thinking"))
    fx, fy = (next(n for n, f in enumerate(m["files"]) if f["runtime"] == "litert-lm" and f["set"] == "w8") for m in (x, y))
    x["files"][fx], y["files"][fy] = y["files"][fy], x["files"][fx]
    eq(any("name is that of" in e for e in ml.validate(c)), True, "a sibling model's file of the same size is an error")
    eq(broken(lambda m: m["files"].append(dict(m["files"][0]))), True, "a file listed twice is an error")
    eq(broken(lambda m: m["files"][0].update(answers={"cpu": {"result": "pass", "on": "x", "date": "x", "record": "none.json"}})), True,
       "a pass without its record is an error")
    of = lambda result, usable, on: {"cpu": {"result": result, "usable": usable, "on": on}}  # noqa: E731
    recs = {("r/done", "s", "x"): of("pass", True, 1), ("r/last", "s", "x"): of("fail", False, 2), ("r/fail", "s", "x"): of("fail", True, 3),
            ("a/other", "t", "x"): of("fail", False, 4), ("a/other", "s", "y"): of("fail", False, 5)}
    with patch.object(ml, "records", lambda: recs):
        eq(ml.stored_answers({"sha256": "s", "runtime": "x"})["cpu"]["on"], 2,
           "of the records of one file under several names a failing one counts, before all one that is not usable")
        eq(ml.stored_answers({"sha256": "u", "runtime": "x"}), {}, "a file without a record has no answers")
    two = {k: v for k, v in recs.items() if k[0] != "r/last"}
    with patch.object(ml, "records", lambda: two):
        eq(ml.stored_answers({"sha256": "s", "runtime": "x"})["cpu"]["on"], 3, "of a passing and a failing record of one file the failing one counts")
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
    proposal_cases()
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
    # a file that only a weekly list written by hand runs: its id is in the catalog, the app was built without it
    compiled = ml.compiled_ids()
    ids = {e["id"] for v in json.loads(ml.catalog(d)).values() if isinstance(v, list) for e in v} | set(compiled.values())
    named = {platform: {ml.catalog_id(f, compiled) for f in ml.in_hand_lists(d, platform, compiled)} for platform in ("mac", "ios")}
    for platform in named:
        eq(sorted(named[platform] - ids), [], f"every file of the hand-written weekly lists is in the catalog ({platform})")
    eq("litert-community/LFM3-1.7B-LiteRT/LFM3-1.7B_int4_gpu_ekv2048" in named["mac"] & ids - set(compiled.values()), True, "one of the Mac's is not in the app's own list")
    eq("bartowski/Qwen_Qwen3.5-0.8B-GGUF/Qwen_Qwen3.5-0.8B-Q4_0" in named["ios"] & ids, True, "a list that times two files of one runtime counts as such a list")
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
    for name in ("mac-weekly-v1", "dashboard-tracked-v1-mac", "dashboard-tracked-onchange-v1-mac", "dashboard-tracked-onchange-v1-ios",
                 "dashboard-tracked-onchange-v1-android"):
        for block in re.split(r"\n(?=# ---|# From a Mac)", (ml.ROOT / "matrices" / f"{name}.cells").read_text()):
            rows = [x for x in block.splitlines() if x and not x.startswith("#") and " exclude=" not in x and " native-benchmark-20x128 " not in x]
            rests = {next((o for o in x.split() if o.startswith("cooldown=")), "") for x in rows}
            eq(len(rests) <= 1, True, f"{name}: the rows of one set rest alike: {block.splitlines()[0][:70] if block else ''} {sorted(rests)}")
    c2 = copy.deepcopy(d)
    heavy = next(m for m in c2["models"] if m["id"] == "gemma-4-26b-a4b-it")
    gpu_file = "litert-community/gemma-4-26B-A4B-it-litert-lm/gemma-4-26B-A4B-it-gpu"
    heavy["follow"] = [{"ref": gpu_file + ".litertlm", "on": ["mac"]}]
    mine = [x for x in ml.platform_rows(c2, "mac", True)[0] if x.startswith(f"mac litert-lm {gpu_file} ")]
    eq([x.split(" turns=")[1].split()[0] for x in mine], ["gemma-4-26b-a4b-it-w4-1k", "gemma-4-26b-a4b-it-w4-forced"],
       "a followed file with the bits of a set that runs in turns runs in the same turns, once a task")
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
