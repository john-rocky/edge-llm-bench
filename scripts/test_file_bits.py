"""models/file-bits.json for the files of ExecuTorch, ONNX Runtime and Core AI and the two OptiQ folders of MLX: no width that the file cannot hold, and every record finds its file."""
import copy
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import render_leaderboard as board  # noqa: E402

BITS = json.loads((ROOT / "models/file-bits.json").read_text())
RECIPES = json.loads((ROOT / "models/ortgenai-recipes.json").read_text())["recipes"]
FORMATS = ("pte", "onnx", "coreai")
# Bytes of the files that hold the weights: an ExecuTorch file, main.mlirb with the per-layer table beside it; ONNX: its recipe says it.
BYTES = {
    "2517e337fbe6da0850a9bc1dfbe015690def3aedc362534429744735e9e110a3": 468633472,
    "76b68b2c2735f3808aff9f13bde07043fda24aad2be774aa1ff3d2ea750b553d": 1204252288,
    "3eaddfbb49027f99d1b192abc3ddfb55ded6772a88fdde85c3042573e4dabdfa": 2469400832,
    "4d1777e5954e46fd129d7374db11797499b43395ede79dba83325d3f7930bd03": 473321344,
    "2b065106b8724cedccc596968ddd6ab01105220d8b5cdcd9d8de89f0db466931": 1226510208,
    "f85156f26c564155117de1e435c57b77828bf6b3d40eb2a051fefb0a661aea9c": 2527502976,
    "f1db0147579216e39dad7c747ebc9331fb44b9165330805ee2bb12a1a213f384": 3964857088,
    "52113a3a591d0d6b80803eef467e3090f1edd0b59afbfab2acb772e7cbe1d02a": 628164608,
    "909f0e6d48ff2833be56f74ca9a84278954dd6fe54bada454ea4920f5e8aeb33": 1536819200,
    "3bbca9c11d9d79faa8d3136ffec63bcc41a4bba6a8ebd0f2a4a621698f83e412": 2915458688,
    "9752caf7f72d1d38e2f3e63409f70312f6791ca6772bbace4a0b364905fed8b8": 335678144,
    "5f58dce72acf96f503cf010a6d40b6dfd60fe6cc57746f6db18ee1068d858032": 968606951,
    "61e2cc9d9d63b483968b5e91c208d12b256e505636ea6743e022aae153cf9263": 968500583,
    "9942c85b98d16a122a948bd1dfe787f1f1e280781d9513310f0804ad4705d5f3": 2263457254,
    "dc5a2f58c10a08e722871e323218394f7220368a69e168b8b8f3fe44f291f6e0": 437105844,
    "80230756a2911173fb5dbf5e6ceede4f85a0ef1c9791b6261a3ad9a2d4813028": 1390452091,
    "72e59b1183218c5174f8aaa89a704a64221ebab7e4490c63a215d69989bc5e7b": 2481553746,
    "fb5c352a56155c7638f9a6d428eeb3dc12f3740a7487db2b0f20018815908078": 1378564597 + 2348810448,
    "f9749ae8cecc171b008fdaaf57e9cf3798073ffb4e54dc6cca70261f25c3f777": 2730966555 + 2818572496,
    "910f6199875c26c83c877e066d5f6eb48a9f961106043f60fe67f8414b2d5ea0": 4270441092,  # MLX, without the picture part
    "c5282bff87b4e168d0b63e0eaea34e4ea72bf582e395ebd2009d3b3a0a171f2c": 3498459266 + 3023979920,
}
BYTES.update({r["model_onnx_sha256"]: sum(f["bytes"] for n, f in r["files"].items() if n.startswith("model.onnx")) for r in RECIPES})
BESIDE = 36e6  # the most bytes of a file here that are no weight of the four groups: graph, rotary tables, norms, two masks of 2,048 x 2,048


def wrong(key, entry):
    """What in an entry its own numbers or the size of its file contradict, "" = nothing."""
    for name, g in entry["groups"].items():
        codes = sum(int(w) * share for w, share in g["widths"].items())
        scales = 1.25 if any("group 32" in form for form in g["forms"]) else 1.16  # what may stand beside the codes: a 32-bit scale for 32 INT4 codes
        if not codes - .001 <= g["bpw"] <= codes * scales:
            return f"{name}: {g['bpw']} bits a weight with codes of {codes:g}"
        width, share = max(g["widths"].items(), key=lambda x: x[1])
        if g["width"] != (width if share >= .98 else "mixed"):
            return f"{name}: called {g['width']} at {g['widths']}"
    size = sum(g["weights"] * g["bpw"] for g in entry["groups"].values()) / 8
    return "" if key not in BYTES or -.0005 * size <= BYTES[key] - size <= BESIDE else f"{size:.0f} bytes of weights in a file of {BYTES[key]}"


class Entries(unittest.TestCase):
    mine = {k: e for k, e in BITS.items() if e["format"] in FORMATS or k in BYTES}

    def test_every_width_fits_its_file(self):
        for key, entry in self.mine.items():
            with self.subTest(file=entry["read_from"]):
                self.assertEqual(wrong(key, entry), "")
        self.assertLessEqual(set(BYTES), set(self.mine))

    def test_a_made_up_width_does_not(self):
        seen = 0
        for key, entry in self.mine.items():
            for name, g in entry["groups"].items():
                for width in (2, 3, 4, 6, 8):
                    if len(g["widths"]) == 1 and str(width) in g["widths"] or abs(width - g["bpw"]) < .7:
                        continue  # the width itself, or one that takes as many bytes as the mix of two
                    made = copy.deepcopy(entry)
                    made["groups"][name].update(width=str(width), widths={str(width): 1.0})
                    with self.subTest(file=entry["read_from"], group=name, width=width):
                        self.assertNotEqual(wrong(key, made), "")
                        bpw = made["groups"][name]["bpw"] = round(width * g["bpw"] / sum(int(w) * s for w, s in g["widths"].items()), 3)
                        if key in BYTES and g["weights"] * abs(bpw - g["bpw"]) / 8 > BESIDE:  # also when the bits a weight are made up to go with it
                            seen += 1
                            self.assertNotEqual(wrong(key, made), "")
        self.assertGreater(seen, 200)

    def test_a_phone_names_an_onnx_folder_by_its_recipe(self):
        for recipe in RECIPES:
            graph = recipe["model_onnx_sha256"]
            point = dict(model_id=recipe["model_id"], model_file="genai_config.json", quant=recipe["label"])
            self.assertEqual(board._bits(point), BITS[graph])
            self.assertEqual(BITS[graph]["read_from"], f"{recipe['model_id']}/{recipe['folder']}/model.onnx")
            self.assertIsNone(board._bits(dict(point, quant="int4")))
            self.assertIsNone(board._bits(dict(point, quant=point["quant"] + " / another folder")))
            self.assertIsNone(board._bits(dict(point, model_sha256="b" * 64)))

    def test_records_find_their_file(self):
        labels, named = {(r["model_id"], r["label"]): r["model_onnx_sha256"] for r in RECIPES}, 0
        for r in board.load("device-runs.csv"):
            if not re.search("^core-ai|^executorch|^onnx|-OptiQ-", r["runtime"] + " " + r["model_id"]) or r["model_id"] in UNKNOWN:
                continue
            entry = board._bits(r)
            self.assertIsNotNone(entry, (r["runtime"], r["model_id"], r["model_file"], r["model_sha256"]))
            if r["runtime"].startswith("onnx"):  # the phones' records name the folder's genai_config.json; their label says which folder
                self.assertEqual(entry, BITS[labels[r["model_id"], r["quantization"]]])
                named += not r["model_sha256"]
        self.assertGreater(named, 0)

    def test_the_public_executorch_files_for_the_cpu(self):
        """Three sizes made the same way: a record names one by its sha256, or by the name it has beside its recipe (iPhone)."""
        for size in ("0.6B", "1.7B", "4B"):
            name = f"Qwen3-{size}-ET1.5.1-xnnpack-8da4w-g32-emb4g32-ctx2048"
            entry = board._bits({"model_id": f"own-export/{name}", "model_file": f"{name}.pte", "model_sha256": ""})
            self.assertEqual(entry["read_from"], f"mlboydaisuke/edge-llm-bench-executorch/Qwen3-{size}/{name}.pte")
            self.assertEqual({g: x["widths"] for g, x in entry["groups"].items()}, dict.fromkeys(("body", "embedding", "head"), {"4": 1.0}))


# Core AI runs of 2026-08-26 whose records name no file: their bits stay unknown.
UNKNOWN = ("core-ai/lfm2.5-1.2b-gpu", "core-ai/minicpm5-1b-gpu", "core-ai/qwen3-0.6b-gpu")

if __name__ == "__main__":
    unittest.main()
