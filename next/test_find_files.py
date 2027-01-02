"""Offline checks of file inspection and Hub selection."""
import hashlib, io, json, os, sys, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path
from struct import pack
from unittest.mock import Mock, patch
from urllib.parse import unquote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fetch
import find_files as ff

REAL = HERE / "testdata" / "hub"  # the Hub's own answers, only the fields that are read
BASE, REPO, REV = "example/Example-2B", "example-a/Example-2B-GGUF", "a" * 40
QWEN, LFM = "Qwen/Qwen3-0.6B", "LiquidAI/LFM2.5-1.2B-Instruct"
SORT = "&sort=downloads&direction=-1"
PUBLISHERS = tuple(ff.read(HERE / "lists")["publishers"])
WIDTHS = {
    "Qwen3-0.6B.litertlm": 8, "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm": 4,
    "LFM2.5-1.2B-Instruct_int4.litertlm": 4, "LFM2.5-1.2B-Instruct_int8.litertlm": 8,
    "model.onnx": 4,
    "Qwen3-0.6B-Q8_0.gguf": 8, "Qwen3-0.6B-Q4_0.gguf": 4,
    "LFM2.5-1.2B-Instruct-Q4_0.gguf": 4, "LFM2.5-1.2B-Instruct-Q8_0.gguf": 8,
    "Qwen3-0.6B-MLX-4bit": 4, "Qwen3-0.6B-8bit": 8, "Qwen3-0.6B-4bit": 4,
    "LFM2.5-1.2B-Instruct-MLX-4bit": 4, "LFM2.5-1.2B-Instruct-MLX-8bit": 8,
}

def sha(data):
    return hashlib.sha256(data).hexdigest()

def gguf(code=2, **metadata):
    def string(value):
        data = value.encode()
        return pack("<Q", len(data)) + data
    data = pack("<4sIQQ", b"GGUF", 3, 1, len(metadata))
    for key, value in metadata.items():
        data += string(key)
        data += pack("<I", 8) + string(value) if isinstance(value, str) else pack("<II", 4, value)
    return data + string("layer.weight") + pack("<IQQIQ", 2, 256, 256, code, 0)

def tensor(bits, key="layer"):
    data = json.dumps({key + ".weight": {"dtype": "U32", "shape": [256, bits * 8]},
                       key + ".scales": {"dtype": "F16", "shape": [256, 4]}}).encode()
    return pack("<Q", len(data)) + data

def measured(src, *args):
    bits = WIDTHS[Path(src.url).name]
    return {"groups": {"body": {"widths": {str(bits): 1}}}, "bpw": bits}

def genai(provider=None, name="model.onnx"):
    options = [{provider: {"enable_cuda_graph": "0"}}] if provider else []
    return json.dumps(dict(model=dict(decoder=dict(filename=name, session_options=dict(provider_options=options))))).encode()

class Hub:
    def __init__(self, base=BASE):
        self.calls, self.pages, self.details, self.files = [], {}, {}, {}
        self.query = f"/api/models?filter=base_model:quantized:{base}&limit=100&full=true"
        self.pages[self.query] = []
        if base == BASE:
            self.add(BASE, {"README.md": b""})
        else:
            for line in (REAL / "INDEX.tsv").read_text(encoding="utf-8").splitlines():
                file, address, _ = line.split("\t")
                page = self.pages[address] = json.loads((REAL / file).read_text(encoding="utf-8"))
                if isinstance(page, list):
                    self.details.update({i["id"]: i for i in page})

    def add(self, repo, files, downloads=0, **fields):
        siblings = []
        for name, data in files.items():
            siblings.append(dict(rfilename=name, size=len(data), lfs={"sha256": sha(data)}))
            self.files[repo, name] = data
        tags = [] if repo == BASE else ["base_model:quantized:" + BASE]
        info = dict(id=repo, siblings=siblings, sha=REV, tags=tags, downloads=downloads) | fields
        self.pages[f"/api/models/{repo}?blobs=true"] = info
        if repo != BASE:
            self.pages[self.query].append(info)
        return info

    def __call__(self, url, first=None, last=None):
        path = unquote(url.removeprefix(ff.mb.HUB))
        self.calls.append((path, first, last))
        if path.startswith("/api/"):
            if "?" in path and "blobs" not in path and not path.endswith(SORT):
                raise AssertionError(path)
            key = path.removesuffix(SORT)
            if key in self.pages or key.startswith("/api/models?"):
                page = self.pages.get(key, [])
            else:
                info = self.details[key.split("/", 3)[3].split("?")[0]]
                rows = [dict(s, size=20_000_000, lfs={"sha256": sha(s["rfilename"].encode())}) for s in info["siblings"]]
                page = dict(info, siblings=rows)
            return json.dumps(page).encode()
        repo, tail = path[1:].split("/resolve/")
        _, name = tail.split("/", 1)
        bits = WIDTHS.get(repo.split("/")[1])
        if (repo, name) in self.files:
            data = self.files[repo, name]
        elif name.endswith("/genai_config.json"):
            data = genai(next((p for p in ("cuda", "webgpu") if "/" + p + "/" in name), None))
        elif name.endswith(".json"):
            cfg = {"quantization": {"bits": bits, "group_size": 64}} if bits and name == "config.json" else {}
            data = json.dumps(cfg).encode()
        elif name.endswith(".gguf"):
            data = gguf({4: 2, 8: 8}[WIDTHS[name]])
        elif name.endswith(".safetensors"):
            data = tensor(bits)
        else:
            data = b"LITERTLM" if name.endswith(".litertlm") else b""
        return data if first is None else data[first:last + 1].ljust(last - first + 1, b"\0")

    def ranges(self):
        return [url for url, start, _ in self.calls if start is not None]

class Listed(dict):
    def file_of(self, mark):
        return None

class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tempfile.mkdtemp(dir=tmp.name))
        for mock in (patch.dict(os.environ, BENCH_CACHE=tmp.name),
                     patch.object(ff.fetch, "look", side_effect=AssertionError("unexpected network")),
                     patch.object(ff.mb, "open_hub", side_effect=AssertionError("unexpected Hub request")),
                     patch.object(ff.mb, "read_litertlm", measured),
                     patch.object(ff.mb, "litertlm_sections", return_value=[])):
            mock.start()
            self.addCleanup(mock.stop)
        self.hub = Hub()

    def replay(self, model, expected, folders=()):
        hub = Hub(model)
        found = ff.find(model, hub, PUBLISHERS)
        self.assertEqual(found.model_entry["base"], model)
        self.assertCountEqual([((r["kind"], r["facts"]["bits"]), r["from"][3:]) for r in found.taken],
                              [*expected.items(), *((("onnx", "4"), path) for path in folders)])
        self.assertTrue(all(r["model"] == found.model_entry["id"] for r in found.taken + found.others))
        self.assertLessEqual(len(hub.calls), 80)
        self.assertNotIn("Search stopped", " ".join(found.left_out))
        return hub, found

    @patch.object(ff.mb, "read_onnx", measured)
    def test_qwen(self):
        prefix = "onnx-community/Qwen3-0.6B-ONNX/onnxruntime/"
        hub, found = self.replay(QWEN, {
            ("gguf", "8"): "Qwen/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q8_0.gguf",
            ("gguf", "4"): "ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0.gguf",
            ("litertlm", "8"): "litert-community/Qwen3-0.6B/Qwen3-0.6B.litertlm",
            ("litertlm", "4"): "litert-community/Qwen3-0.6B/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm",
            ("mlx", "4"): "lmstudio-community/Qwen3-0.6B-MLX-4bit/",
            ("mlx", "8"): "mlx-community/Qwen3-0.6B-8bit/"},
            [prefix + path for path in ("cpu_and_mobile/cpu-int4-kld-block-128/", "cuda/cuda-int4-kld-block-128/", "webgpu/webgpu-int4-kld-block-32/")])
        self.assertCountEqual([r["made_for"][0] for r in found.taken if r["kind"] == "onnx"],
                              [dict(processor=p, runtime="onnxruntime-genai" + suffix)
                               for p, suffix in (("cpu", ""), ("gpu", "-cuda"), ("gpu", "-ep-webgpu"))])
        self.assertFalse(any(f["kind"] == "onnx" for f in found.others))
        left = "\n".join(found.left_out)
        self.assertLessEqual(len(hub.ranges()), 20)
        self.assertEqual(len(hub.calls), len(set(hub.calls)))
        self.assertFalse(any("Qwen3-0.6B-Base?" in path for path, _, _ in hub.calls))
        for word in ("Base", "Embedding", "Reranker", "ASR", "merry", "abliterated"):
            self.assertIn(f"({word})", left)
        self.assertIn(QWEN + ": 1 the original weights", left)
        self.assertTrue(any("bartowski/Qwen_Qwen3-" in f["from"] for f in found.others))
        self.assertFalse(any("Embedding" in f["from"] or "-Base" in f["from"] for f in found.others))
        self.assertFalse(any("merry" in path or "bartowski/" in path for path in hub.ranges()))
        with patch.object(ff.fetch, "look", hub), patch.object(ff, "read", return_value=Listed(publishers=PUBLISHERS)), \
                patch.object(ff.mb.HubFile, "_get", lambda file, spans: [hub(file.url, start, end - 1) for start, end in spans]), \
                patch.object(ff.fetch, "page", wraps=ff.fetch.page) as page, redirect_stdout(io.StringIO()) as out:
            ff.main(QWEN)
        page.assert_any_call(ff.API + "/" + QWEN + "?blobs=true")
        lines = out.getvalue().splitlines()
        self.assertLess(len(lines), 40)
        self.assertEqual(json.loads(lines[0]), found.model_entry)
        self.assertIn("gguf 8 639.4 MB", lines[1])
        shown = lines[1 + len(found.taken):]
        self.assertIn("1 " + found.others[0]["from"][3:], shown[0])
        self.assertTrue(shown[14].startswith("15 "))
        self.assertEqual(shown[15], f"and {len(found.others)-15} more")
        self.assertIn("1 chip-specific file", shown[16:])

    def test_liquid(self):
        _, found = self.replay(LFM, {
            ("gguf", "4"): LFM + "-GGUF/LFM2.5-1.2B-Instruct-Q4_0.gguf",
            ("gguf", "8"): LFM + "-GGUF/LFM2.5-1.2B-Instruct-Q8_0.gguf",
            ("mlx", "4"): LFM + "-MLX-4bit/", ("mlx", "8"): LFM + "-MLX-8bit/",
            ("litertlm", "4"): "litert-community/LFM2.5-1.2B-Instruct/LFM2.5-1.2B-Instruct_int4.litertlm",
            ("litertlm", "8"): "litert-community/LFM2.5-1.2B-Instruct/LFM2.5-1.2B-Instruct_int8.litertlm"})
        self.assertFalse(any(f["kind"] == "onnx" for f in found.others))
        self.assertIn("litert-community/LFM2.5-1.2B-Instruct: 2 chip-specific file", found.left_out)

    def test_gate(self):
        model, repo = "google/gemma-3-1b-it", "example/gemma-3-1b-it-GGUF"
        hub = Hub(model)
        hub.add(repo, {"example.gguf": gguf()}, tags=["base_model:quantized:" + model])
        found = ff.find(model, hub)
        self.assertEqual(found.model_entry["base"], model)
        self.assertEqual(found.taken[0]["from"], "hf:" + repo + "/example.gguf")
        self.assertEqual(found.left_out, [model + ":1: private or gated repository. Ask for access at "
                                         "https://huggingface.co/google/gemma-3-1b-it and set HF_TOKEN."])
        self.assertEqual(len(hub.ranges()), 1)

    @patch.object(ff.mb, "read_onnx", measured)
    def test_relations(self):
        self.assertIn("conversion of " + QWEN, ff.find(QWEN + "-GGUF", Hub(QWEN)).model_entry["note"])
        for tag in ("finetune", "adapter", "merge", ""):
            tags = [f"base_model:{tag}:{BASE}"] if tag else []
            hub = Hub()
            hub.add(REPO, {"one.gguf": gguf()}, tags=tags, cardData={"base_model": [BASE]})
            self.assertEqual(ff.find(REPO, hub).model_entry["base"], REPO)
            found = ff.find(BASE, hub)
            self.assertEqual(len(found.taken), int(not tag))
            if tag:
                self.assertIn(tag, found.left_out[0])
        for tags in ([], ["base_model:quantized:" + BASE + "-Base"],
                     ["base_model:quantized:" + BASE, "base_model:finetune:" + BASE]):
            hub = Hub()
            hub.add(REPO, {"two.gguf": gguf()}, tags=tags, cardData={})
            self.assertIn("different base model", ff.find(BASE, hub).left_out[0])
            self.assertFalse(hub.ranges())

    def test_original_weights(self):
        repo = BASE + "-Instruct"
        for name, cfg, types, expected in (
                ("model.safetensors", {}, {}, repo),
                ("model.safetensors", {"quantization": {"bits": 4}}, {}, BASE),
                ("mlx/model.safetensors", {}, {}, BASE),
                ("model.safetensors", {}, {"F16": 8, "U32": 8}, BASE),
                ("model.safetensors", {}, {"BF16": 8, "F32": 8}, repo)):
            with self.subTest(name=name, cfg=cfg, types=types):
                hub = Hub()
                hub.add(repo, {name: tensor(4), "config.json": json.dumps(cfg).encode(), "q.gguf": gguf()},
                        safetensors={"parameters": types})
                found = ff.find(repo, hub)
                self.assertEqual(expected, found.model_entry["base"])
                if expected == repo:
                    self.assertEqual(["hf:" + repo + "/q.gguf"], [f["from"] for f in found.taken])

    def test_no_extra_word(self):
        for repo in (REPO, "example-a/Example-GGUF"):
            self.hub.add(repo, {"model.safetensors": tensor(4)}, safetensors={"parameters": {"F16": 8}})
            self.assertEqual(BASE, ff.find(repo, self.hub).model_entry["base"])

    def test_card_without_a_base(self):
        repo = BASE + "-Instruct"
        self.hub.add(repo, {"q.gguf": gguf()}, tags=[], cardData={})
        found = ff.find(repo, self.hub)
        self.assertEqual(repo, found.model_entry["base"])
        self.assertEqual(["hf:" + repo + "/q.gguf"], [f["from"] for f in found.taken])

    def test_words(self):
        self.assertEqual(ff.extra_word("example-a/GGUF", BASE), "GGUF")
        for suffix in ("GGUF", "MLX-4bit", "int4", "Q8_0", "LiteRT", "LiteRT-LM", "litertlm", "litert-lm-int8", "ONNX", "onnx-genai", "example-a-bnb-4bit"):
            self.assertIsNone(ff.extra_word("example-a/example_Example-2B-" + suffix, BASE))
        nemotron = "nvidia/NVIDIA-Nemotron-3.5-Nano-4B-BF16"
        for title, word in (("Nemotron-3.5-Nano-4B-GGUF",) * 2, ("NVIDIA-Nemotron-3.5-Nano-4B-MLX-4bit",) * 2,
                            ("NVIDIA-Nemotron-3.5-Nano-4B-Coder-GGUF", "Coder"), ("Nemotron-3.5-Mini-4B-GGUF", "Mini")):
            self.assertEqual(word, ff.extra_word("example-a/" + title, nemotron))
        for org in ("example", "example-a", "example-b"):
            self.hub.add(org + "/Example-2B-new-GGUF", {"other.gguf": gguf()})
        found = ff.find(BASE, self.hub, ("example-a",))
        self.assertEqual([f["note"] for f in found.others], ["unknown word new"] * 2)
        self.assertEqual(found.left_out, ["example-b/Example-2B-new-GGUF: different model name (new)"])
        self.assertFalse(self.hub.ranges())

    def test_a_shorter_name(self):
        """A known publisher whose page says what the files were made from may leave out a part of the name; an unknown one may not."""
        base = "example/Example-2B-Instruct"
        hub = self.hub
        hub.add(base, {"README.md": b""}, tags=[])
        hub.query = hub.query.replace(BASE, base)
        hub.pages[hub.query] = []
        tag = {"tags": ["base_model:quantized:" + base]}
        for org, name, code in (("example-a", "Example-2B-GGUF", 8), ("example-b", "Example-2B-GGUF", 2), ("example-a", "Example-2B-Coder-GGUF", 2)):
            hub.add(f"{org}/{name}", {"file.gguf": gguf(code)}, **tag)
        found = ff.find(base, hub, ("example-a",))
        self.assertEqual(["hf:example-a/Example-2B-GGUF/file.gguf"], [f["from"] for f in found.taken])
        self.assertEqual(["unknown word Coder"], [f["note"] for f in found.others])
        self.assertEqual(["example-b/Example-2B-GGUF: different model name (Example-2B-GGUF)"], found.left_out)

    def test_priority_and_stop(self):
        self.hub.add(REPO, {"Q8_0.gguf": gguf(), "wide.gguf": gguf(1)}, 2)
        self.hub.add("example/Example-2B-GGUF", {"Q4_0.gguf": gguf(8)}, 1)
        self.hub.add("example-b/Example-2B", {"popular.gguf": gguf()}, 500)
        self.hub.add("example-c/Example-2B", {"more.gguf": gguf()}, 600)
        for publishers, second in [(("example-a", "example-b"), "Q8_0.gguf"), ((), "more.gguf")]:
            self.hub.calls.clear()
            found = ff.find(BASE, self.hub, publishers)
            self.assertEqual([(Path(f["from"]).name, f["facts"]["bits"]) for f in found.taken],
                             [("Q4_0.gguf", "8"), (second, "4")])
            self.assertEqual(len(self.hub.ranges()), 2)
            self.assertEqual(len(found.others), 3)
            self.assertTrue(all(not row["facts"] for row in found.others))

    def test_mix_named_after_the_width_before_a_shorter_name(self):
        self.hub.add(REPO, {"Q2_K.gguf": gguf(10), "Q3_K_S.gguf": gguf(11), "Q4_K_M.gguf": gguf(12), "Q6_K.gguf": gguf(14), "Q8_0.gguf": gguf(8)})
        self.assertEqual([("Q8_0.gguf", "8"), ("Q4_K_M.gguf", "4")],
                         [(Path(f["from"]).name, f["facts"]["bits"]) for f in ff.find(BASE, self.hub).taken])

    def test_budget(self):
        self.hub.add(REPO, {f"{i}.gguf": gguf() for i in range(65)})
        found = ff.find(BASE, self.hub)
        self.assertEqual([len(found.taken), len(found.others), len(set(self.hub.ranges()))], [1, 64, 1 + ff.VAIN])
        self.assertIn("not read, 4 others of this kind brought no new width", found.others[-1]["note"])
        with patch.object(ff, "MOST", 5):
            self.assertIn("Search stopped after 5 requests", ff.find(BASE, self.hub).left_out[-1])

    def test_header_all_over_the_file(self):
        self.hub.add(REPO, {"4.gguf": gguf()})
        with patch.object(ff, "SPREAD", 0):
            row, = ff.find(BASE, self.hub).others
        self.assertEqual([row["note"], row["facts"]], ["not read, its header lies all over the file", {}])

    def test_known_file_is_not_read(self):
        data = gguf()
        self.hub.add(REPO, {"4.gguf": data})
        listed = {"kind": "gguf", "facts": {"bits": "8"}, "make_up": "as listed"}
        found = ff.find(BASE, self.hub, known={"sha256:" + sha(data): listed}.get)
        self.assertEqual([found.taken[0]["facts"], found.taken[0]["make_up"], found.taken[0]["public"]], [{"bits": "8"}, "as listed", True])
        self.assertEqual(self.hub.ranges(), [])

    def test_makers_page_names_another_base(self):
        self.hub.add("example/Example-2B-GGUF", {"4.gguf": gguf()}, tags=["base_model:quantized:example/Example-2B-Base"])
        self.hub.add("other/Example-2B-GGUF", {"4.gguf": gguf()}, tags=["base_model:quantized:example/Example-2B-Base"])
        found = ff.find(BASE, self.hub)
        self.assertEqual([(r["from"], r["note"]) for r in found.others],
                         [("hf:example/Example-2B-GGUF/4.gguf", "its page names example/Example-2B-Base")])
        self.assertIn("other/Example-2B-GGUF: different base model", found.left_out)

    def test_skips(self):
        names = ["LICENSE", ".gitattributes", "a.md", "pic.jpg", "imatrix.gguf", "tokenizer.gguf",
                 "mtp.gguf", "draft.gguf", "mmproj.gguf", "projector.gguf", "adapter.gguf", "sm1234.pte",
                 "example-00002-of-00003.gguf", "example-00003-of-00003.gguf", "config.json", "model.safetensors"]
        self.hub.add(REPO, dict.fromkeys(names, b"{}") | {"wide.gguf": gguf(1), "other.gguf": gguf(**{
            "general.architecture": "example-assistant"}), "third.gguf": gguf(**{"general.architecture": "dflash"})})
        found = ff.find(BASE, self.hub)
        self.assertCountEqual(found.left_out, [REPO + ": " + s for s in (
            "4 draft model", "2 projector", "1 adapter", "1 chip-specific file", "2 later part of a split file",
            "1 the original weights")])
        wide, = found.others
        self.assertIn("16 bits is outside 4 and 8", wide["note"])
        self.assertEqual(len(self.hub.ranges()), 3)

    def test_folder(self):
        files = {"config.json": b'{"quantization":{"bits":4,"group_size":64}}', "README.md": b"text",
                 "a.safetensors": tensor(4, "a"), "b.safetensors": tensor(4, "b")}
        for name, data in files.items():
            (self.folder / name).write_bytes(data)
        self.hub.add(REPO, files)
        self.hub.add(BASE, {"sub/" + n: v for n, v in files.items()})
        marked = {n: sha(v) for n, v in files.items() if n != "README.md"}
        for what in [self.folder, "hf:" + REPO, "hf:" + BASE + "/sub/"]:
            row, note = ff.describe(what, self.hub)
            self.assertEqual(row["facts"], {"bits": "4"}, note)
            self.assertEqual(row["bytes"], sum(len(v) for n, v in files.items() if n.endswith(".safetensors")))
            self.assertEqual(row["mark"], "sha256:" + ff.mb.content_key(marked))
            self.assertTrue(row["from"].endswith("/"))
        for name in ("metadata.json", "genai_config.json", "export.onnx"):
            extra = self.folder / name
            extra.write_bytes(b"{}")
            with self.subTest(name):
                local, _ = ff.describe(self.folder)
                self.assertEqual(row["mark"], local["mark"])
                self.assertEqual(local["mark"], fetch.mark_of(self.folder))
                self.assertEqual(local["bytes"], fetch.size_of(self.folder))
            extra.unlink()
        row, _ = ff.describe("hf:" + REPO, self.hub)
        self.assertEqual(row["also"], [f"rev:{REPO}@{REV}", "name:" + REPO + "/"])
        row, _ = ff.describe("hf:mlx-community/Qwen3-0.6B-4bit/", Hub(QWEN))
        self.assertEqual(row["facts"], {"bits": "4"})
        siblings = Hub(QWEN).pages["/api/models/mlx-community/Qwen3-0.6B-4bit?blobs=true"]["siblings"]
        self.assertEqual(row["bytes"], sum(s["size"] for s in siblings if s["rfilename"].endswith(".safetensors")))
        self.assertRegex(row["mark"], "sha256:[0-9a-f]{64}")

    def test_core_folder(self):
        files = {"main.mlirb": b"ML\xefR", "metadata.json": b"{}", "data/weights": b"data"}
        self.hub.add(REPO, {"sub/" + n: d for n, d in files.items()})
        row, _ = ff.describe("hf:" + REPO + "/sub/", self.hub)
        self.assertEqual(row["kind"], "coreai")
        self.assertEqual(row["mark"], "sha256:" + ff.mb.content_key({n: sha(d) for n, d in files.items()}))

    def test_mixed_folder(self):
        from scripts.test_model_bits_onnx import Model, TINY
        config = dict(TINY, quantization=dict(bits=4, group_size=64))
        for doc, kinds in ((b"{}", ["mlx"]), (genai("cuda"), ["mlx", "onnx"])):
            hub = Hub()
            hub.add(REPO, {"model.safetensors": tensor(4), "config.json": json.dumps(config).encode(),
                           "model.onnx": Model({"gate": 8, "o": 8}).bytes(), "genai_config.json": doc})
            found = ff.find(BASE, hub)
            self.assertCountEqual(kinds, [f["kind"] for f in found.taken])

    def test_genai_budget(self):
        self.hub.add(REPO, {f"{i}/genai_config.json": b"{}" for i in range(ff.MOST)}, downloads=10)
        self.hub.add("other/Example-2B", {"q.gguf": gguf()})
        self.assertEqual(["gguf"], [f["kind"] for f in ff.find(BASE, self.hub).taken])

    @patch.object(ff.mb, "read_onnx", measured)
    def test_genai_exclusions(self):
        files = {}
        for folder, provider in (("a", "qnn"), ("qnn", "cuda"), ("draft", "cuda"), ("main-int4", "cuda")):
            files.update({folder + "/genai_config.json": genai(provider), folder + "/model.onnx": b"graph",
                          folder + "/config.json": b"{}"})
        self.hub.add(REPO, files)
        found = ff.find(BASE, self.hub)
        self.assertEqual(["hf:" + REPO + "/main-int4/"], [f["from"] for f in found.taken + found.others])
        for reason in ("made for qnn", "chip-specific file", "draft model"):
            self.assertIn(reason, " ".join(found.left_out))

    @patch.object(ff.mb, "read_onnx", measured)
    def test_relative_decoder_and_pipeline(self):
        pipeline = dict(model=dict(decoder=dict(pipeline=[{"a": {"filename": "model.onnx"}}])))
        self.hub.add(REPO, {"genai_config.json": genai("cuda", "./model.onnx"), "model.onnx": b"x",
                            "config.json": b"{}", "pipe/genai_config.json": json.dumps(pipeline).encode(),
                            "pipe/model.onnx": b"x"})
        found = ff.find(BASE, self.hub)
        self.assertEqual(1, len(found.taken))
        self.assertIn("pipeline", " ".join(found.left_out))

    @patch.object(ff.mb, "read_onnx", measured)
    def test_provider_sets(self):
        import run
        files = {}
        for folder, providers in (("a", ["cuda", "webgpu"]), ("b", ["cuda"]), ("c", ["webgpu"]), ("d", ["webgpu", "cuda"])):
            decoder = dict(filename="model.onnx", session_options=dict(provider_options=[{p: {}} for p in providers]))
            files[folder + "/genai_config.json"] = json.dumps(dict(model=dict(decoder=decoder))).encode()
            files[folder + "/config.json"] = files[folder + "/model.onnx"] = b"{}"
        self.hub.add(REPO, files)
        found = ff.find(BASE, self.hub)
        self.assertEqual(["a", "b", "c"], [Path(f["from"]).name for f in found.taken])
        for provider in ("cuda", "webgpu"):
            ids = run.first_of_each(found.taken, "pc", "Windows", "gpu", ff.PROVIDERS[provider])
            self.assertEqual({found.taken[0]["id"]}, ids)

    @patch.object(ff.mb, "read_onnx", measured)
    def test_identical_provider_folders(self):
        files = {"model.onnx": b"x", "genai_config.json": genai(), "config.json": b"{}"}
        self.hub.add(REPO, {p + "/" + n: v for p in ("cpu", "gpu") for n, v in files.items()})
        row, = ff.find(BASE, self.hub).taken
        self.assertEqual({"cpu", "gpu"}, {p["processor"] for p in row["made_for"]})
        for folder in ("cpu", "gpu"):
            self.assertIn(f"name:{REPO}/{folder}/model.onnx", row["also"])

    def test_decoder_members(self):
        from scripts.test_model_bits_onnx import Model, TINY
        from programs.ortgenai_replies import local_weights
        model = Model({"gate": 8, "o": 8}, outside=True)
        graph = model.bytes().replace(b"model.onnx.data", b"weights-001.bin")
        files = {"genai_config.json": genai("cuda", "sub/model.onnx"), "config.json": json.dumps(TINY).encode(),
                 "sub/model.onnx": graph, "sub/weights-001.bin": bytes(model.data), "tokenizer.json": b"{}"}
        unused = {"README.md": b"text", "sub/model.onnx.data": bytes(model.data), "other.onnx": b"x",
                  "web/genai_config.json": genai("webgpu"), "web/model.onnx": graph}
        self.hub.add(REPO, {**files, **unused})
        row, note = ff.describe("hf:" + REPO, self.hub)
        self.assertEqual({"bits": "4"}, row["facts"], note)
        self.assertEqual(len(graph) + model.data, row["bytes"])
        self.assertEqual("sha256:" + ff.mb.content_key({n: sha(v) for n, v in files.items()}), row["mark"])
        self.assertNotIn("name:" + REPO + "/web/model.onnx", row["also"])
        for name, data in {**files, **unused}.items():
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.assertEqual(row["mark"], fetch.mark_of(self.folder))
        self.assertEqual(row["bytes"], fetch.size_of(self.folder))
        data = self.folder / "sub/weights-001.bin"
        blob = self.folder.parent / "blob"
        data.rename(blob)
        bad, note = ff.describe(self.folder)
        self.assertFalse(bad["facts"])
        self.assertIn("weights-001.bin", note)
        if os.name != "nt":
            data.symlink_to(blob)
            with local_weights(self.folder) as stage:
                self.assertFalse((stage / "sub/weights-001.bin").is_symlink())
                self.assertEqual(row["mark"], fetch.mark_of(stage))

    def test_named_decoder(self):
        from scripts.test_model_bits_onnx import Model, TINY
        model = Model({"gate": 8, "o": 8}, outside=True)
        graph = model.bytes().replace(b"model.onnx.data", b"other.onnx.data")
        files = {"genai_config.json": genai("cuda", "other.onnx"), "config.json": json.dumps(TINY).encode(),
                 "model.onnx": b"unused", "other.onnx": graph, "other.onnx.data": bytes(model.data),
                 "tokenizer.json": b"{}", "source.safetensors": b"original"}
        self.hub.add(REPO, files)
        for name, data in files.items():
            (self.folder / name).write_bytes(data)
        found = ff.find(BASE, self.hub)
        self.assertEqual([REPO + ": 1 ONNX files not named by a genai_config.json"], found.left_out)
        hub, = found.taken
        self.assertEqual("hf:" + REPO + "/", hub["from"])
        self.assertEqual(REV, hub["revision"])
        self.assertIn(f"rev:{REPO}@{REV}/other.onnx", hub["also"])
        self.assertIn("name:" + REPO + "/tokenizer.json", hub["also"])
        local, note = ff.describe(self.folder)
        self.assertFalse(note)
        self.assertEqual(len(graph) + model.data, fetch.size_of(self.folder))
        for row in (hub, local):
            self.assertEqual({"bits": "4"}, row["facts"])
            self.assertEqual("4 bit 0.7000, 8 bit 0.3000; 6.183 bits per weight", row["make_up"])
            self.assertEqual(len(graph) + model.data, row["bytes"])
            self.assertEqual(fetch.mark_of(self.folder), row["mark"])
            self.assertIn("sha256:" + sha(graph), row["also"])
        self.assertFalse(any(n.endswith(".data") for n in self.hub.ranges()))

    def test_provider_and_folder_names(self):
        for name, provider, target in (("cpu-int4-rtn-block-32-acc-level-4", None, dict(processor="cpu", runtime="onnxruntime-genai")),
                                       ("gpu-int4-rtn-block-32", None, dict(processor="gpu")),
                                       ("cpu-int4", "dml", dict(processor="gpu", runtime="onnxruntime-genai-directml")),
                                       ("plain", None, None)):
            self.hub.add(REPO, {name + "/genai_config.json": genai(provider), name + "/model.onnx": b"graph"})
            row, _ = ff.describe(f"hf:{REPO}/{name}", self.hub, known=lambda _: dict(kind="onnx", facts={"bits": "4"}))
            self.assertEqual([target] if target else None, row.get("made_for"))

    def test_missing_decoder(self):
        self.hub.add(REPO, {"genai_config.json": genai(), "else.onnx": b"x", "bad/genai_config.json": b"{}"})
        found = ff.find(BASE, self.hub)
        self.assertFalse(found.taken + found.others)
        self.assertIn(REPO + ": 2 genai_config.json without its decoder", found.left_out)
        self.assertFalse(self.hub.ranges())

    def test_split_and_wrong_base(self):
        self.hub.add(REPO, {"a-00001-of-00002.gguf": gguf(2, **{"split.count": 2, "split.tensors.count": 2}),
                            "a-00002-of-00002.gguf": gguf(8), "b.gguf": gguf(8, **{
                                "general.base_model.0.repo_url": "example/Example-3B"})})
        found = ff.find(BASE, self.hub)
        self.assertEqual(len(found.taken), 1)
        self.assertIn("4 bit 0.50, 8 bit 0.50", found.taken[0]["make_up"])
        self.assertIn("different base model (example/Example-3B)", " ".join(found.left_out))

    def test_a_header_that_names_what_the_model_was_made_from(self):
        """The company's own file comes before another maker's, also when its header names the model before the training."""
        before = {"general.base_model.0.repo_url": "https://huggingface.co/" + BASE + "-Base"}
        own, other = "example/Example-2B-GGUF", "other/Example-2B-GGUF"
        for page in (dict(tags=["base_model:finetune:" + BASE + "-Base"]), dict(cardData={"base_model": BASE + "-Base"}), {}):
            hub = Hub()
            hub.add(BASE, {"README.md": b""}, **page)
            hub.add(own, {"4.gguf": gguf(**before)})
            hub.add(other, {"4.gguf": gguf()}, downloads=9)
            found = ff.find(BASE, hub)
            self.assertEqual([f["from"] for f in found.taken], [f"hf:{own if page else other}/4.gguf"])
            self.assertEqual(any("different base model" in line for line in found.left_out), not page)
            row, _ = ff.describe(f"hf:{own}/4.gguf", hub)
            self.assertEqual(row["model"], BASE if page else BASE + "-Base")
        # A file beside the model's own weights
        hub = Hub()
        hub.add(BASE, {"4.gguf": gguf(**before)}, tags=["base_model:finetune:" + BASE + "-Base"])
        self.assertEqual(ff.describe(f"hf:{BASE}/4.gguf", hub)[0]["model"], BASE)

    def test_marks_and_ranges(self):
        name = "sub/Q4_0 extra.gguf"
        data = gguf(8) + bytes(1_000_000)
        info = self.hub.add(REPO, {name: data})
        what = "hf:" + REPO + "/" + name
        rev, alias = f"rev:{REPO}@{REV}/{name}", "name:" + what[3:]
        row, note = ff.describe(what, self.hub)
        self.assertEqual(row["mark"], "sha256:" + sha(data))
        self.assertEqual(row["also"], [rev, alias])
        self.assertEqual(row["facts"], {"bits": "8"}, note)
        self.assertEqual(self.hub.calls[-1], (f"/{REPO}/resolve/{REV}/{name}", 0, 2 * ff.mb.BLOCK - 1))
        del info["siblings"][0]["lfs"]
        self.assertEqual(ff.describe(what, self.hub)[0]["mark"], "sha256:" + sha(data))
        info["siblings"][0]["size"] = 30_000_000
        self.assertEqual(ff.describe(what, self.hub)[0]["mark"], rev)
        del info["sha"]
        self.assertEqual(ff.describe(what, self.hub)[0]["mark"], alias)

    def test_a_file_on_the_hub_costs_it_one_question(self):
        """The pieces come from where the Hub's answer points, over connections that stay open."""
        data = tensor(4) + bytes(3 * ff.mb.BLOCK)
        spans = [(0, 10), (10, 20), (ff.mb.BLOCK, ff.mb.BLOCK + 5), (3 * ff.mb.BLOCK, 3 * ff.mb.BLOCK + 7)]
        source = ff.Source(REPO, "model.gguf", REV, len(data))
        store = "https://store.example/there"
        with patch.object(ff.mb, "open_hub", return_value=Mock(url=store, __enter__=lambda r: r, __exit__=lambda *_: None)) as hub, \
             patch.object(ff.mb.HubFile, "_range", lambda _, first, last: data[first:last]):
            for _ in range(2):
                self.assertEqual([data[a:b] for a, b in spans], list(source._get(spans)))
        self.assertEqual((1, 6), (hub.call_count, source.asked))

    def test_width_without_a_lock(self):
        path = self.folder / "example.gguf"
        path.write_bytes(gguf(8))
        with patch.object(ff.fetch, "_lock", side_effect=PermissionError("read only")):
            row, note = ff.describe(path)
        self.assertEqual((row["facts"], note), ({"bits": "8"}, ""))
        self.assertEqual(row["mark"], "sha256:" + sha(path.read_bytes()))

    def test_offline_hub(self):
        def offline(url):
            raise OSError("offline")
        row, note = ff.describe("hf:" + BASE + "/model.gguf", offline)
        self.assertIn("offline", note)
        self.assertEqual(row["model"], BASE)
        self.assertEqual(row["facts"], {})

    def test_headers(self):
        path = self.folder / "Q4_0.pte"
        path.write_bytes(gguf(8, **{"general.architecture": "example", "example.nextn_predict_layers": 1}))
        row, note = ff.describe(path)
        self.assertEqual((row["kind"], row["facts"]), ("gguf", {"bits": "8"}))
        self.assertIn("draft model inside", note)
        path.write_bytes(gguf(999))
        row, note = ff.describe(path)
        self.assertEqual(row["facts"], {})
        self.assertIn("unknown ggml type 999", note)
        path.write_bytes(b"1234ET12")
        self.assertIn("no .recipe.json", ff.describe(path)[1])
        for arch in ("dflash", "eagle3"):       # it has a kind of its own, whatever else it holds
            path.write_bytes(gguf(8, **{"general.architecture": arch, arch + ".nextn_predict_layers": 1}))
            self.assertEqual("draft model of another kind", ff.describe(str(path))[1])

    def test_a_split_file_on_this_computer(self):
        """For a split file, combine shard digests the same way for local files, Hub entries and downloads."""
        with tempfile.TemporaryDirectory() as tmp:
            for part, code in ((1, 2), (2, 8)):
                (Path(tmp) / f"x-0000{part}-of-00002.gguf").write_bytes(gguf(code, **{"split.count": 2}))
            path = Path(tmp) / "x-00001-of-00002.gguf"
            row, _ = ff.describe(str(path))
            self.assertEqual(fetch.mark_of(path), row["mark"])
            self.assertEqual(fetch.size_of(path), row["bytes"])

    def test_tenth(self):
        def bits(widths):
            return ff.bits_of({"groups": {"body": {"widths": widths}}, "bpw": 6.12})
        self.assertEqual(bits({"8": .485, "4": .515}), ("4", "4 bit 0.52, 8 bit 0.48; 6.1 bits per weight"))
        self.assertEqual(bits({"2": .0999, "5": .1, "16": .8001})[0], "8")
        with self.assertRaisesRegex(ValueError, "no width holds a tenth of the body"):
            bits({str(i): .09 for i in range(1, 12)})

    def test_missing(self):
        found = ff.find("Qwen/No-Such-Model", Hub(QWEN))
        self.assertIsNone(found.model_entry)
        self.assertIn("Invalid username or password", found.left_out[0])
        self.assertIn("No public model found. Try ORG/NAME", found.left_out[-1])

if __name__ == "__main__":
    unittest.main()
