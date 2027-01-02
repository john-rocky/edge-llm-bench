"""A file added to a listed model is measured beside the one that goes first, whatever its runtime is."""
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import beside_on as tool

MAC = [{"machine": "kind:Mac", "processor": "gpu"}]


def line(key, kind="gguf", **more):
    return {"id": key, "model": "m", "kind": kind, "from": "hf:org/repo/" + key, "facts": {"bits": "4"}, **more}


def put(rows, *new, before=None):
    files = {f["id"]: f for f in rows}
    old = before or {k: f for k, f in files.items() if k not in new}
    return {k: f["beside_on"] for k, f in tool.lines_with(files, old, new, lambda f: ["one"]).items()}


def taken(rows, beside, kind, cpu):
    return tool.run.first_of_each([dict(f, **({"beside_on": beside[f["id"]]} if f["id"] in beside else {})) for f in rows], "", kind, cpu, "one")


class BesideOn(unittest.TestCase):
    def test_a_file_of_any_runtime(self):
        for kind in ("gguf", "mlx", "onnx", "litertlm"):
            rows = [line("old", kind), line("new", kind)]
            beside = put(rows, "new")
            self.assertEqual({"new": [{"machine": "*"}]}, beside)
            self.assertEqual({"old", "new"}, taken(rows, beside, "Linux", "cpu"))

    def test_the_name_and_the_page_narrow_it(self):
        for name, more, words in (("M_int4_mac_gpu_v0200.litertlm", {}, MAC), ("M_int4_gpu_composite.litertlm", {}, [{"processor": "gpu"}]),
                                  ("M_machine.gguf", {}, [{"machine": "*"}]), ("M.gguf", {"made_for": [{"machine": "kind:Mac"}]}, [{"machine": "kind:Mac"}])):
            with self.subTest(name):
                self.assertEqual({name: words}, put([line("old"), line(name, **more)], name))

    def test_names_of_published_files(self):
        gpu = [{"processor": "gpu"}]
        for name, words in (("gemma-4-E2B-it-gpu.litertlm", gpu), ("M-cpu.litertlm", [{"processor": "cpu"}]), ("M-mac-gpu.litertlm", MAC), ("M_GPU.gguf", gpu)):
            with self.subTest(name):
                self.assertEqual({name: words}, put([line("old"), line(name)], name))
        for name in ("gemma-4-E2B-it-web.litertlm", "M_NPU_Uncompiled.litertlm", "M_Google_Tensor_G5.litertlm", "M_intel_LNL.litertlm",
                     "M_Qualcomm_SM8750.litertlm", "M.sm8550.litertlm", "M-mtp.gguf"):
            with self.subTest(name):
                self.assertEqual({}, put([line("old"), line(name)], name))

    def test_the_file_that_went_first_stays_beside_the_new_one(self):
        old, new = line("old"), line("M_mac_gpu", first_on=MAC)
        beside = put([old, new], "M_mac_gpu", before={"old": old})
        self.assertEqual({"old": MAC}, beside)
        self.assertEqual({"old", "M_mac_gpu"}, taken([old, new], beside, "Mac", "gpu"))
        self.assertEqual({"old"}, taken([old, new], beside, "Mac", "cpu"))
        # it goes first by its place in the list
        self.assertEqual({"old": [{"machine": "*"}]}, put([line("new"), old], "new", before={"old": old}))

    def test_a_second_start_changes_nothing(self):
        rows = [line(k) for k in ("new", "old1", "old2", "old3")]
        for n in range(3):
            beside = put(rows, "new")
            self.assertEqual({"old1": [{"machine": "*"}]} if n == 0 else {}, beside)
            rows = [dict(f, **({"beside_on": beside[f["id"]]} if f["id"] in beside else {})) for f in rows]
        # a new file that does not go first takes nothing from the others
        self.assertEqual({}, put([line("old1"), line("old2"), line("new", first_on=[{"machine": "my desk"}])], "new"))
        # places that are there stay
        had = [{"machine": "kind:Linux", "processor": "gpu"}]
        self.assertEqual({"M_mac_gpu": [{"machine": "kind:Mac", "processor": "gpu"}, *had]}, put([line("old"), line("M_mac_gpu", beside_on=had)], "M_mac_gpu"))

    def test_what_needs_no_word(self):
        self.assertEqual({}, put([line("new")], "new"))
        self.assertEqual({}, put([line("old", facts={"bits": "8"}), line("new")], "new"))
        self.assertEqual({}, put([line("old", "mlx"), line("new")], "new"))
        self.assertEqual({}, put([line("old"), line("new", **{"with": {"draft": "d"}})], "new"))
        by_hand = [{"machine": "my desk"}]
        self.assertEqual({"new": by_hand + [{"machine": "*"}]}, put([line("old"), line("new", beside_on=by_hand)], "new"))

    def test_the_list_on_disk(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            lists = root / "next/lists"
            copytree(tool.ROOT / "next/lists", lists)
            rows = [json.loads(x) for x in (lists / "files.jsonl").read_text(encoding="utf-8").splitlines()]
            one = next(f for f in rows if f["kind"] == "gguf" and not f.get("with") and f.get("facts", {}).get("bits") == "4" and "first_on" not in f)
            with (lists / "files.jsonl").open("a", encoding="utf-8") as h:
                h.write(json.dumps(dict(model=one["model"], kind="gguf", id="new", facts={"bits": "4"}, **{"from": "hf:org/repo/new.gguf"})) + "\n")
            before = (lists / "files.jsonl").read_bytes()
            def call(*args):
                with patch.object(tool, "ROOT", root), patch.object(sys, "argv", ["beside_on.py", *args]), redirect_stdout(io.StringIO()) as out:
                    tool.main()
                return out.getvalue()
            self.assertIn("1 lines changed. Nothing written.", call("new", "--dry-run"))
            self.assertEqual(before, (lists / "files.jsonl").read_bytes())
            self.assertIn("beside_on: new ", call("new"))
            after = (lists / "files.jsonl").read_bytes()
            self.assertEqual(before.splitlines()[:-1], after.splitlines()[:-1])
            self.assertIn("beside_on", json.loads(after.splitlines()[-1]))
            self.assertEqual("0 lines changed.\n", call("new"))
            self.assertEqual(after, (lists / "files.jsonl").read_bytes())


if __name__ == "__main__":
    unittest.main()
