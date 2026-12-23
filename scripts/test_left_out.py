#!/usr/bin/env python3
"""The files of listed models that no list takes (scripts/left_out.py): a made-up Hub, no network.

  python3 scripts/test_left_out.py
"""
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import left_out as lo
import model_bits
import newest_files as nf

BASE = "Maker/Thing-1.5B"


def row(repo, file, runtime, sha, size=1):
    return {"repo": repo, "file": file, "runtime": runtime, "sha256": sha, "bytes": size, "shards": 1}


class LeftOut(unittest.TestCase):
    def setUp(self):
        self.d = {"devices": {"m4max": {"max_file_bytes": 100}}, "models": [
            {"base": BASE, "files": [row("litert-community/Thing-1.5B", "a.litertlm", "litert-lm", "a"), row("bartowski/Thing-1.5B-GGUF", "Thing-1.5B-Q4_0.gguf", "llama.cpp", "q", 101),
                                     row("mlx-community/Thing-1.5B-4bit", "", "mlx-swift", "m")],
             "unread": [{"ref": "litert-community/Thing-1.5B/broken.litertlm", "error": "ValueError: no graph"}]},
            {"base": "Maker/Gone-1B", "retired": {"date": "2026-01-01"}, "files": []}]}
        tag = [f"base_model:{BASE}", f"base_model:quantized:{BASE}"]
        self.repos = {      # id: [commit, tags, {file: (sha, day)}]
            "litert-community/Thing-1.5B": ["1", tag, {"a.litertlm": ("a", "2026-12-01"), "a_qualcomm_sm8850.litertlm": ("b", "2026-12-02"), "z_new.litertlm": ("z", "2026-12-02"),
                                                      "broken.litertlm": ("c", "2026-12-02"), "README.md": (None, "2026-12-20")}],
            "bartowski/Thing-1.5B-GGUF": ["1", tag, {"Thing-1.5B-Q4_0.gguf": ("q", "2026-12-01"), "Thing-1.5B-IQ4_XS.gguf": ("i", "2026-12-01"),
                                                     "Thing-1.5B-BF16-00001-of-00002.gguf": ("s", "2026-12-01"), "Thing-1.5B-BF16-00002-of-00002.gguf": ("t", "2026-12-01")}],
            "mlx-community/Thing-1.5B-4bit": ["1", tag, {"model.safetensors": ("m", "2026-12-01")}],
            "mlx-community/Thing-1.5B-MLX-6bit": ["1", [], {"model.safetensors": ("n", "2026-12-01"), "x/model.safetensors": ("n", "2026-12-03")}],
            "onnx-community/Thing-1.5B-ONNX": ["1", tag, {"onnx/model_q4.onnx": ("o", "2026-12-01")}],
            "somebody/thing-phone": ["1", tag + ["executorch"], {"model.pte": ("p", "2026-12-01")}],
            "Maker/Thing-1.5B": ["1", [], {"model.safetensors": ("w", "2026-11-01")}],
            "Maker/Thing-1.5B-Coder-GGUF": ["1", ["base_model:finetune:" + BASE], {"c.gguf": ("f", "2026-12-01")}],
            "bartowski/Other-1.5B-GGUF": ["1", ["base_model:quantized:Other/Other-1.5B"], {"o.gguf": ("e", "2026-12-01")}]}
        self.down, self.trees = set(), []
        self.enterContext(mock.patch.object(model_bits, "hub_pages", self.hub_pages))

    def hub_pages(self, path):
        if path.startswith("models?"):
            key, value = path[7:].split("&")[0].split("=")
            if value in self.down:
                raise urllib.error.URLError("no answer")
            return [{"id": r, "sha": x[0], "tags": x[1]} for r, x in self.repos.items() if (r.split("/")[0] == value if key == "author" else value in x[1])]
        repo = path.removeprefix("models/").split("/tree/")[0]
        self.trees.append(repo)
        if repo in self.down:
            raise urllib.error.URLError("no answer")
        return [{"path": n, "size": 7, "lastCommit": {"date": day + "T00:00:00Z"}, **({"lfs": {"oid": sha, "size": 7}} if sha else {})}
                for n, (sha, day) in self.repos[repo][2].items()]

    def reasons(self, got):
        return {x["ref"]: x["reason"] for x in got["files"]}

    def test_each_kind_with_its_reason(self):
        got = lo.read(self.d, {}, "2026-12-24")
        self.assertEqual(self.reasons(got), {
            "litert-community/Thing-1.5B/a_qualcomm_sm8850.litertlm": "made for one chip or the browser, or a part of a model, by its name (qualcomm)",
            "litert-community/Thing-1.5B/z_new.litertlm": "a form the lists have not taken in",
            "litert-community/Thing-1.5B/broken.litertlm": "it could not be read: ValueError: no graph",
            "bartowski/Thing-1.5B-GGUF/Thing-1.5B-Q4_0.gguf": "larger than the 1e-07 GB that the Mac of the lists takes",
            "bartowski/Thing-1.5B-GGUF/Thing-1.5B-IQ4_XS.gguf": "a quantization the lists do not take",
            "bartowski/Thing-1.5B-GGUF/Thing-1.5B-BF16-00001-of-00002.gguf": "a quantization the lists do not take",
            "mlx-community/Thing-1.5B-MLX-6bit": "an MLX folder at a width the lists do not take",
            "onnx-community/Thing-1.5B-ONNX/onnx/model_q4.onnx": "the model list holds no ONNX files",
            "somebody/thing-phone/model.pte": "its repository does not carry the model's name"})
        self.assertEqual((got["read_on"], got["not_read"]), ("2026-12-24", []))
        one = next(x for x in got["files"] if x["ref"].endswith("model.pte"))
        self.assertEqual(one, {"ref": "somebody/thing-phone/model.pte", "sha256": "p", "day": "2026-12-01", "base": BASE, "runtime": "executorch",
                               "reason": "its repository does not carry the model's name"})
        self.assertEqual(next(x["day"] for x in got["files"] if x["runtime"] == "mlx-swift"), "2026-12-03", "the day of its newest weights")

    def test_only_a_changed_repository_is_read_again(self):
        first = lo.read(self.d, {}, "2026-12-24")
        self.trees.clear()
        second = lo.read(self.d, json.loads(json.dumps(first)), "2026-12-25")
        self.assertEqual((self.trees, second["files"], second["read_on"], second["since"]), ([], first["files"], "2026-12-25", "2026-12-24"))
        self.assertEqual(lo.news(first, second), [])
        r = self.repos["bartowski/Thing-1.5B-GGUF"]
        r[0], r[2]["Thing-1.5B-Q5_K_M.gguf"] = "2", ("5", "2026-12-25")
        r[2]["Thing-1.5B-Q3_K_M.gguf"] = ("3", "2026-12-20")    # it was there before the first reading: no news
        third = lo.read(self.d, second, "2026-12-26")
        self.assertEqual(self.trees, ["bartowski/Thing-1.5B-GGUF"])
        self.assertEqual(lo.news(second, third), [f"left out: {BASE}: bartowski/Thing-1.5B-GGUF: Thing-1.5B-Q5_K_M.gguf: a quantization the lists do not take"])
        self.assertIn("bartowski/Thing-1.5B-GGUF/Thing-1.5B-Q3_K_M.gguf", self.reasons(third))
        del self.repos["somebody/thing-phone"]
        self.assertNotIn("somebody/thing-phone/model.pte", self.reasons(lo.read(self.d, third, "2026-12-27")))

    def test_other_content_than_the_list_has(self):
        self.repos["litert-community/Thing-1.5B"][2]["a.litertlm"] = ("A2", "2026-12-23")
        self.assertIn("the list holds older content", self.reasons(lo.read(self.d, {}, "2026-12-24"))["litert-community/Thing-1.5B/a.litertlm"])

    def test_what_was_not_read_is_said_and_the_rest_stays(self):
        first = lo.read(self.d, {}, "2026-12-24")
        self.down = {"bartowski", "litert-community/Thing-1.5B"}
        self.repos["litert-community/Thing-1.5B"][0] = "2"
        got = lo.read(self.d, first, "2026-12-25")
        self.assertEqual(got["files"], first["files"])
        self.assertEqual([x.split(":")[0] for x in got["not_read"]], ["bartowski", "litert-community/Thing-1.5B"])
        self.down = set()
        self.trees.clear()
        self.assertEqual((lo.read(self.d, got, "2026-12-26")["not_read"], self.trees), ([], ["litert-community/Thing-1.5B"]))

    def test_so_many_a_start(self):
        with mock.patch.object(lo, "PER_START", 5):
            got = lo.read(self.d, {}, "2026-12-24")
            self.assertEqual((len(self.trees), got["not_read"]), (5, ["2 repositories wait for the next starts, 5 a start"]))
            self.assertRegex(lo.news({}, got)[0], r"are in no list so far, 2 repositories are not read yet \(")
            again = lo.read(self.d, got, "2026-12-25")
        self.assertEqual((len(self.trees), again["not_read"]), (7, []))
        self.assertEqual(lo.news(got, again), [], "older files that were only read today")

    def test_a_fine_tune_by_the_hubs_own_word(self):
        """A repository with the model's name holds the model in another form; one with a name of its own does not."""
        bases, tags = {BASE.lower(): BASE}, [f"base_model:{BASE}", f"base_model:finetune:{BASE}"]
        self.assertEqual([lo.base_of(r, tags, bases, {}) for r in ("litert-community/Thing-1.5B", "a/Thing-1.5B-GGUF", "Maker/Thing-1.5B-Coder-GGUF")], [BASE, BASE, None])

    def test_the_first_reading_is_one_line(self):
        got = lo.news({}, lo.read(self.d, {}, "2026-12-24"))
        self.assertEqual(len(got), 1)
        self.assertRegex(got[0], r"^left out: 9 public files of the listed models are in no list \(2 a quantization the lists do not take; .*\); each later one gets a line$")

    def test_what_another_program_reads(self):
        """newest_files.left_out(): from the file alone, None before the first reading."""
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "left.json"
            with mock.patch.object(nf, "setting", lambda key: str(path) if key == "left_out_file" else ""), \
                    mock.patch.object(model_bits, "hub_pages", side_effect=AssertionError("asked the Hub")):
                self.assertIsNone(nf.left_out())
                path.write_text(json.dumps({"read_on": "2026-12-24", "since": "2026-12-20", "files": [{"ref": "x"}], "not_read": ["y"], "repos": {}}))
                self.assertEqual(nf.left_out(), {"read_on": "2026-12-24", "files": [{"ref": "x"}], "not_read": ["y"]})


if __name__ == "__main__":
    unittest.main()
