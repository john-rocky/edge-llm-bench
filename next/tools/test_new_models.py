#!/usr/bin/env python3
"""Tests of new_models.py: which model of the pages goes into the lists, and why another one stays out. No network."""
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "next"), str(ROOT / "next/tools")]
import new_models as new        # noqa: E402

SHA = "ab" * 20
STANDARD = re.sub(r"(?m)^Copyright .*$", "Copyright (c) 2026 Alibaba Cloud", (ROOT / "LICENSE").read_text(encoding="utf-8"))      # the MIT licence


def page(models):
    """The table split over two script parts, as the site sends it."""
    text = '{"x":1,"models":' + json.dumps(models) + ',"y":2}'
    return "".join(f"<script>self.__next_f.push([1,{json.dumps(x)}])</script>" for x in (text[:40], text[40:]))


class Rules(unittest.TestCase):
    def test_the_name_that_is_shown(self):
        listed = [("Granite 4.2 3B", "ibm-granite/granite-4.2-3b"), ("Granite 4.0 H 350M", "ibm-granite/granite-4.0-h-350m"), ("granite-4.0-micro", "ibm-granite/granite-4.0-micro"),
                  ("Gemma 4 12B", "google/gemma-4-12B-it"), ("Other Nano 1B", "other/granite-nano-1b")]
        for base, name in {"ibm-granite/granite-4.1-3b": "Granite 4.1 3B", "ibm-granite/granite-4.2-30b": "Granite 4.2 30B", "ibm-granite/granite-5.0-h-1.5b": "Granite 5.0 H 1.5B",
                           "Qwen/Qwen3.5-9B": "Qwen3.5-9B", "ibm-granite/granite-4.0-micro": None, "ibm-granite/granite-nano-1b": None, "new/granite-4.1-3b": None,
                           "ibm-granite/4.2-3b": None, "ibm-granite/granite-5.0-30b-a3b": "Granite 5.0 30B A3B", "google/gemma-3-12B-it": "Gemma 3 12B",
                           "google/gemma-3-12B": "Gemma 3 12B", "google/gemma-3-12B-pt": None, "ibm-granite/granite-5.0-3b-it": None}.items():
            self.assertEqual(new.written(base, listed), name, base)

    def test_names(self):
        models = [("IBM", "Granite 4.2 3B", None), ("Mistral", "Ministral 3 8B", None), ("NVIDIA", "Nemotron 3.5 Bolt E4B", None),
                  ("Google", "Gemma 4 E2B", None), ("Alibaba", "Qwen3.5 4B", None), ("Liquid AI", "LFM3-1.7B", None)]
        for base in ("ibm-granite/granite-4.2-3b", "mistralai/Ministral-3-8B-Instruct-2512", "Qwen/Qwen3.5-4B",
                     "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-BF16", "google/gemma-4-E2B-it", "LiquidAI/LFM3-1.7B"):
            self.assertTrue(new.on_page(base, models), base)
        for base in ("ibm-granite/granite-4.2-30b", "ibm-granite/granite-4.2-3b-vision", "google/gemma-4-E4B-it",
                     "LiquidAI/LFM3-17B", "LiquidAI/LFM31-7B", "Qwen/Qwen3-54B",  # the point counts
                     "someone/Qwen3.5-4B", "unsloth/Qwen3.5-4B", "someone/granite-4.2-3b"):  # and so does the maker
            self.assertFalse(new.on_page(base, models), base)

    def test_an_unknown_maker_brings_nothing_in(self):
        models = [("New Lab", "Thing 1B", None)]
        self.assertEqual((new.named("newlab/Thing-1B", models), new.on_page("newlab/Thing-1B", models)), ({"New Lab"}, False))

    def test_a_name_without_its_size_needs_the_pages_size(self):
        base = "nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-BF16"
        for params, there in ((31.6, True), (120, False), (None, False)):
            self.assertEqual(new.on_page(base, [("NVIDIA", "Nemotron 3.5 Lightning", params)]), there)

    def test_what_a_readme_says_of_its_licence(self):
        said = new.readme_licence
        card = "---\nlicense: apache-2.0\n---\n# Model\n7. [License](#license)\n\n{}\n\n## Citation\n\nx\n"
        for body, tag, words in (
                ("## License\n\nApache 2.0.", "apache-2.0", "Apache 2.0."),
                ("## Licence\nThis model is released under the [Apache License, Version 2.0](https://x/y).", "apache-2.0",
                 "This model is released under the Apache License, Version 2.0."),
                ("### License\n**MIT License**", "mit", "MIT License"),
                ("## License\n\nThis repository and the G9v3 model weights are released under the Apache-2.0 License.", "apache-2.0",
                 "This repository and the G9v3 model weights are released under the Apache-2.0 License."),
                ("## Citation and License\n\n- **License:** Apache-2.0.\n- **Paper:** x", "apache-2.0", "License: Apache-2.0."),
                ("| | |\n|---|---|\n| **License** | [Apache 2.0](https://x/y) |\n| **Date** | x |", "apache-2.0", "License | Apache 2.0"),
                ("- **License:** [Apache 2.0](https://x/y)\n\n**Use:** data of permissive license", "apache-2.0", "License: Apache 2.0")):
            self.assertEqual(said(card.format(body), tag), words, body)
        for body, tag in (
                ("", "apache-2.0"),  # the tag alone
                ("## License\n\nApache 2.0.", "mit"), ("## License\n\nApache 2.0.", None), ("## License\n\nApache 2.0.", "other"),
                ("## License\n\nThe code is released under the MIT License.", "mit"),
                ("## License\n\nApache 2.0. The weights have terms of their own.", "apache-2.0"),
                ("## License\n\nApache 2.0.\n\nSee also the terms of the base model.", "apache-2.0"),
                ("## License\n\nApache 2.0.\n\n## Data license\n\nMIT", "apache-2.0"),
                ("## License\n\nApache 2.0.\n\n## Use\n\nFor non-commercial use.", "apache-2.0"),
                ("- License: Apache 2.0\n- License: MIT", "apache-2.0"),
                ("## License\n\nThis model is licensed under the Apache 2.0 License.\n\nYou must not use it to harm.", "apache-2.0"),
                ("Our data tool is under the Apache 2.0 license.", "apache-2.0"), ("- **Apache 2.0 Licensed:** Fully open", "apache-2.0"),
                ("## License\n\nNot under Apache 2.0.", "apache-2.0"), ("## License\n\nApache 1.0", "apache-2.0"),
                ("<!--\n## License\n\nApache 2.0.\n-->", "apache-2.0"), ("```\n## License\n\nApache 2.0.\n```", "apache-2.0")):
            self.assertIsNone(said(card.format(body), tag), body)

    def test_a_sentence_that_names_the_model(self):
        ask = lambda text, tag, base="openbmb/MiniCPM-o-5_5": new.readme_licence(text, tag, base)
        said = "The MiniCPM-o 5.5 model weights and code are released under the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0)."
        self.assertEqual(ask(f"## License\n\n{said}\n", "apache-2.0"), "The MiniCPM-o 5.5 model weights and code are released under the Apache License 2.0.")
        for text, tag in ((said, "apache-2.0"), (f"## License\n{said}\n", "mit"), (f"## License\n{said} Use in products needs a form.\n", "apache-2.0"),
                          (f"## License\n{said}\nThe vision part has its own terms.\n", "apache-2.0"),
                          ("## License\nThe code of the MiniCPM-o 5.5 model is released under the Apache License 2.0.\n", "apache-2.0"),
                          ("## License\nThe MiniCPM-o 5.5 model code is released under the Apache License 2.0.\n", "apache-2.0")):
            self.assertIsNone(ask(text, tag), text)
        self.assertIsNone(ask(f"## License\n{said}\n", "apache-2.0", "openbmb/MiniCPM-o-4_5"))
        self.assertIsNone(ask(f"## License\n{said}\n", "apache-2.0", None))
        for name, base in (("X 17B", "a/X-1.7B"), ("X-7B", "a/X-7B-Instruct"), ("X 1.7B", "a/X-17B")):
            self.assertIsNone(ask(f"## License\nThe {name} model is released under the Apache License 2.0.\n", "apache-2.0", base), name)
        both = "This model is ready for commercial or non-commercial use.\n## License\nMIT\n"
        self.assertEqual(ask(both, "mit"), "MIT")
        for limit in ("for non-commercial use", "ready for non-commercial use", "ready for commercial or non-commercial use. Not for commercial use", "commercial use needs a form, non-commercial use is free"):
            self.assertIsNone(ask(limit + ".\n## License\nMIT\n", "mit"), limit)

    def test_a_licence_read_before(self):
        front = "---\nlicense: other\nlicense_name: openmdw-1.1\n---\n"
        said = "## License/Terms of Use\n\n**Governing Download Terms:** Use of this model is governed by the [OpenMDW-1.1 model license](https://openmdw.ai/license/1-1/).\n\n"
        ask = new.readme_licence
        self.assertEqual(ask(front + said + "## Next\n", "other"), "Use of this model is governed by the OpenMDW-1.1 model license")
        other = "## License\nUse of this model is governed by the [OpenMDW License Agreement, version 1.1](https://github.com/OpenMDW/OpenMDW/blob/main/1.1/LICENSE.OpenMDW-1.1).\n"
        self.assertEqual(ask(front + other, "other"), "Use of this model is governed by the OpenMDW License Agreement, version 1.1")
        for text, tag in (
                (front + said, "apache-2.0"), (said, "other"), (front.replace("openmdw-1.1", "nvidia-open-model-license") + said, "other"),
                (front.replace("1.1", "1.10") + said, "other"), (front + said.replace("1.1 model", "1.2 model"), "other"),
                (front + said.replace("OpenMDW-1.1", "NVIDIA Open"), "other"), (front + said.replace("openmdw.ai", "example.com"), "other"),
                (front + said + "Use is limited to research.\n", "other"), (front + said.replace("## License/Terms of Use", "## Overview"), "other"),
                (front + said + "## License\nMIT\n", "other"), (front + said + "For non-commercial use.\n", "other"),
                (front + said + "### Additional terms\nThe vision encoder is governed by the Gemma Terms of Use.\n", "other"),
                (front + "## License\nApache 2.0\n", "other")):
            self.assertIsNone(ask(text, tag), text)

    def test_limits_in_other_dress(self):
        ask = new.readme_licence
        mit = "## License\nMIT\n"
        self.assertEqual(ask("A model. This model is ready for commercial or non-commercial use.  More.\n" + mit, "mit"), "MIT")
        for limit in ("This model is not ready for commercial or non-commercial use.",
                      "This model is ready for commercial or non-commercial use only with our written permission.",
                      "For non\u2011commercial use only.", "For non\u2010commercial use only."):
            self.assertIsNone(ask(limit + "\n" + mit, "mit"), limit)
        self.assertIsNone(ask(mit + "### Additional terms\nThe vision encoder has its own.\n", "mit"))
        self.assertIsNone(ask(mit + "## Additional terms\nThe vision encoder has its own.\n", "mit"))
        self.assertEqual(ask("# Card\n" + mit + "## Citation\n### BibTeX\nx\n", "mit"), "MIT")

    def test_page(self):
        models = [{"name": f"Model {i} (Reasoning, Q4_K_M)", "parametersB": i, "creator": {"name": "A"}} for i in range(9)]
        self.assertIn(("A", "Model 3", 3), new.models_of(page(models), 8))
        for html, few, words in ((page(models), 20, "9 models"), ("<html></html>", 1, "no model table"),
                                 (page([{"name": "x"}]), 1, "without its maker")):
            with self.assertRaisesRegex(ValueError, words):
                new.models_of(html, few)


class Whole(unittest.TestCase):
    """The command with the pages, the Hub and add.py stood in for. The shared lists are the real ones, what is added goes to a folder of the test."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.mine = self.tmp / "mine"
        self.mine.mkdir()
        self.repos, self.rows, self.files, self.calls = [], [], {}, []
        self.filler = 25

    def model(self, name, maker="Qwen", page="Alibaba", repo=None, day="2027-01-01", kind="text-generation", licence="apache-2.0", readme="## License\n\nApache 2.0.\n",
              texts=(), **more):
        base = f"{maker}/{name}"
        self.repos.append({"id": repo or f"litert-community/{name}", "tags": [f"base_model:{base}", f"base_model:quantized:{base}"], "pipeline_tag": kind,
                           "lastModified": day + "T00:00:00.000Z", "siblings": [{"rfilename": "model_int8.litertlm"}]})
        self.files[base] = dict(licence=licence, readme=readme, texts=dict(texts), **more)
        if page:
            self.rows.append({"name": name.replace("-", " "), "creatorName": page, "parametersB": 1})
        return base

    def hub_pages(self, path):
        return [x for x in self.repos if x["id"].startswith(re.match(r"models\?author=([^&]+)&", path)[1] + "/")]

    def hub_json(self, path):
        base = path[len("models/"):]
        x = self.files[base]
        if code := x.get("fails"):
            raise urllib.error.HTTPError(path, code, "no", {}, None)
        return {"id": x.get("real", base), "sha": SHA, "tags": [f"license:{x['licence']}"] if x["licence"] else [],
                "siblings": [{"rfilename": n} for n in ("README.md", *x["texts"])]}

    def open_hub(self, url):
        base, name = re.fullmatch(rf"https://huggingface.co/(.+)/resolve/{SHA}/(.+)", url).groups()
        x = self.files[base]
        return io.BytesIO((x["readme"] if name == "README.md" else x["texts"][name]).encode())

    def urlopen(self, request, timeout):
        rows = self.rows + [{"name": f"Filler {i}", "creatorName": "IBM"} for i in range(self.filler)]
        return io.BytesIO(page(rows).encode())

    def add(self, argv, env, **_):
        """next/add.py model BASE --label NAME --only ..., without the Hub."""
        base, label = argv[argv.index("model") + 1], argv[argv.index("--label") + 1]
        self.calls.append(base)
        x, key = self.files[base], base.split("/")[1].lower()
        if "refused" in x:
            return SimpleNamespace(returncode=3, stdout="", stderr=x["refused"])
        parent = x.get("parent", base)      # as add.py does with a quantized copy. None: the parent is listed, and only files come
        out = {"models": [dict(id=key, label=label, base=parent)] if parent else [], "files": [
            {"id": f"{key}/{kind}/{bits}", "model": key, "kind": kind, "from": f"hf:x/{key}-{kind}/{bits}", "facts": {"bits": bits}, "bytes": size}
            for kind, bits, size in x.get("sizes", [("litertlm", "4", 1e9), ("gguf", "4", 1e9)])],
            "nights": [dict(id=f"new-{key}-linux", machine="kind:Linux", when=dict(model=key, processor="cpu", task=["short-chat"], bits=["4"]), days=28)]}
        for name, lines in out.items():
            Path(env["BENCH_MINE"], name + ".jsonl").write_text("".join(json.dumps(y) + "\n" for y in lines))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def run_tool(self, *argv):
        said, told, bits = io.StringIO(), io.StringIO(), new.model_list.model_bits
        with mock.patch.dict(os.environ, BENCH_MINE=str(self.mine)), mock.patch.object(new.urllib.request, "urlopen", self.urlopen), \
                mock.patch.object(bits, "hub_pages", self.hub_pages), mock.patch.object(bits, "hub_json", self.hub_json), \
                mock.patch.object(bits, "open_hub", self.open_hub), mock.patch.object(new.subprocess, "run", self.add), \
                redirect_stdout(said), redirect_stderr(told):
            code = new.main(list(argv))
        return code, said.getvalue() + told.getvalue()

    def added(self):
        path = self.mine / "models.jsonl"
        return [json.loads(x)["base"] for x in path.read_text().splitlines()] if path.exists() else []

    def test_a_new_model_goes_in_once(self):
        base = self.model("Testing-1B")
        code, said = self.run_tool("--dry-run")
        self.assertEqual((code, self.added()), (0, []))
        self.assertIn(f"{base}: would be added (phone, desktop): litertlm 4 bit, gguf 4 bit; 1 nightly rows", said)
        code, said = self.run_tool()
        self.assertEqual((code, self.added()), (0, [base]))
        self.assertEqual([len((self.mine / f"{x}.jsonl").read_text().splitlines()) for x in ("files", "nights")], [2, 1])
        self.calls.clear()
        code, said = self.run_tool()
        self.assertEqual((code, self.added(), self.calls), (0, [base], []))
        self.assertIn("No new model.", said)

    def test_why_one_stays_out(self):
        cases = {
            self.model("Terms-1B", licence="other", texts={"LICENSE": "Ask us first."}): "waits for a person's reading (Qwen/Terms-1B/LICENSE, card: other)",
            self.model("Policy-1B", texts={"LICENSE": "MIT", "USE_POLICY.md": "No harm."}): "waits for a person's reading",
            self.model("Tag-1B", readme="# Card\n"): "its README does not plainly name",
            self.model("Limits-1B", readme="## License\nApache 2.0.\n\nFor non-commercial use.\n"): "its README does not plainly name",
            self.model("Program-1B", readme="# Card\n", texts={"example_usage.py": "print()"}): "its README does not plainly name",
            self.model("Sounds-1B", kind="text-to-speech"): "not a text model's",
            self.model("Thing-1B-Base"): "a base checkpoint",
            self.model("Stranger-1B", maker="someone"): "under another account",
            self.model("Unknown-1B", maker="newlab", page="New Lab"): "the page's maker New Lab has no Hub account",
            self.model("small-1b", maker="ibm-granite", page="IBM"): "--label NAME",
            self.model("Large-1B", sizes=[("litertlm", "4", 1e9), ("mlx", "8", 60e9)]): "30 GB, over 24 GB",
            self.model("Other-1B", sizes=[("gguf", "4", 1e9)]): "no LiteRT-LM file",
            self.model("Refused-1B", refused="first line\nthe words of add.py"): "the words of add.py",
            self.model("Gone-1B", fails=404): "HTTPError",
            self.model("Copy-1B", parent="Qwen/Parent-1B"): "counts its files to Qwen/Parent-1B, and the licence of that one was not read",
            self.model("Twin-1B", parent=None): "counts its files to a model that is listed, and the licence",
            self.model("Renamed-1B", real="Qwen/Qwen3-0.6B"): "which is listed",
            self.model("Moved-1B", real="someone/Moved-1B"): "the Hub calls it someone/Moved-1B now",
            self.model("Code-1B", licence="cc-by-nc-4.0", readme="For non-commercial use. The code is MIT.\n", texts={"LICENSE": STANDARD}): "card: cc-by-nc-4.0",
            self.model("Skipped-1B"): "not followed",
            self.model("Old-1B"): "a retired model"}
        tracked = new.model_list.load()
        tracked["intake_skip"] = {**tracked["intake_skip"], "Qwen/Skipped-1B": "not followed"}
        tracked["models"] = [*tracked["models"], {"base": "Qwen/Old-1B", "retired": {"date": "2026-12-01"}}]
        self.rows.append({"name": "Loose 1B", "creatorName": "Alibaba"})
        self.repos.append({"id": "litert-community/Loose-1B-litert-lm", "tags": [], "pipeline_tag": "text-generation", "siblings": [{"rfilename": "a.litertlm"}]})
        cases["litert-community/Loose-1B-litert-lm"] = "names no single base model"
        good = self.model("Testing-1B", day="2026-12-01")      # read after all of those
        with mock.patch.object(new.model_list, "load", return_value=tracked):
            code, said = self.run_tool()
        self.assertEqual((code, self.added()), (0, [good]), said)
        for base, why in cases.items():
            self.assertRegex(said, f"(?m)^{re.escape(base)}: left out\\. .*{re.escape(why)}")

    def test_a_standard_licence_text_is_enough(self):
        base = self.model("Testing-1B", licence="mit", readme="# Card\n", texts={"LICENSE": STANDARD})
        self.assertEqual((self.run_tool()[0], self.added()), (0, [base]))

    def test_names_to_leave_out(self):
        names = self.tmp / "names.txt"
        for line in ("qwen/testing-1b", "QWEN", "Alibaba", "litert-community/Testing-1B"):
            with self.subTest(line):
                self.repos.clear()
                self.model("Testing-1B")
                names.write_text("\n" + line + "\n")
                code, said = self.run_tool("--leave-out", str(names))
                self.assertEqual((code, self.added(), self.calls), (0, [], []))
                self.assertIn("left out. in the list of names to leave out", said)
        # Another repository of the same base brings the model in, and add.py takes a file of the one that is left out.
        self.repos.clear()
        self.model("Testing-1B")
        self.model("Testing-1B", repo="mlboydaisuke/Testing-1B-litert")
        names.write_text("x/testing-1b-gguf\n")
        code, said = self.run_tool("--leave-out", str(names))
        self.assertEqual((code, self.added()), (0, []))
        self.assertIn("one of its files is of x/testing-1b-gguf", said)
        self.assertEqual(self.run_tool("--leave-out", str(self.tmp / "missing"))[0], 1)
        self.assertEqual(self.added(), [])

    def test_a_named_model_needs_no_page(self):
        base = self.model("Testing-1B", page=None)
        self.assertEqual((self.run_tool()[0], self.added()), (0, []))
        code, said = self.run_tool("--named", base.lower(), "Qwen/Nowhere-1B")
        self.assertEqual((code, self.added()), (0, [base]))
        self.assertIn("Qwen/Nowhere-1B: left out. named, and no LiteRT-LM file", said)

    def test_a_page_or_a_hub_that_cannot_be_read_adds_nothing(self):
        self.model("Testing-1B")
        self.filler = 3
        code, said = self.run_tool()
        self.assertEqual((code, self.added()), (1, []))
        self.assertIn("Nothing added. ValueError: 4 models on the page", said)
        self.filler = 25
        with mock.patch.object(self, "hub_pages", side_effect=ConnectionError("no network")):
            self.assertEqual(self.run_tool()[0], 1)
        with mock.patch.object(self, "urlopen", side_effect=urllib.error.URLError("no network")):
            self.assertEqual(self.run_tool()[0], 1)
        self.assertEqual(self.added(), [])

    def test_a_hub_that_fails_under_one_model(self):
        self.model("Busy-1B", fails=503)
        good = self.model("Testing-1B", day="2026-12-01")
        code, said = self.run_tool()
        self.assertEqual((code, self.added()), (1, [good]), said)
        self.assertIn("Qwen/Busy-1B: left out. HTTPError", said)
        self.repos.clear()
        self.model("Cut-1B", refused="Not read: x:1: timed out. Check Hub access and retry.")
        self.assertEqual(self.run_tool()[0], 1)
        self.repos.clear()
        self.model("Gated-1B", fails=401)
        self.assertEqual(self.run_tool()[0], 0)

    def test_the_newest_first_and_no_more_than_asked(self):
        for n in range(1, 4):
            self.model(f"Testing-{n}B", day=f"2027-01-0{n}")
            self.rows[-1]["parametersB"] = n
        code, said = self.run_tool("--most", "2")
        self.assertEqual((code, self.added()), (0, ["Qwen/Testing-3B", "Qwen/Testing-2B"]))
        self.assertIn("Qwen/Testing-1B: left out. waits for the next run", said)


if __name__ == "__main__":
    unittest.main()
