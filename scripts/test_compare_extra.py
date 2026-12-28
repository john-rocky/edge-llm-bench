"""ExecuTorch and Core AI in `compare`: which files join, their inputs, the capture and the report. No model, no Hub."""
from collections import defaultdict
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import answer_check
import bench_setup
import compare
import compare_extra
import compare_screen
import dashboard_job
import executorch_mac
import model_bits
import model_files
import model_list
import render_leaderboard
import run_mac_matrix
import test_compare as fixtures
import validate_cells

REPO = Path(compare.__file__).resolve().parents[1]
TEXT, NATIVE = compare.TASKS
STEM = "Qwen3-toy-ET1.5.1-xnnpack-dyn8-emb8-ctx2048"
ET_ID = f"own-export/{STEM}"
CORE_ID = "core-ai/qwen3-toy-gpu"
CHECKPOINT = "d" * 40
WHOLE_BITS = {"backend": "XnnpackBackend"}
GROWING, FIXED = ([(28, 1, 8, tokens, 128)] * 2 for tokens in (-2 ** 63, 2048))  # a Core AI file's caches
FIXED_WORDS = ("its caches have a fixed size, and Core AI's engine for the GPU loads only a model whose caches can grow: "
               "export it again with --max-context-length 4096")


def sha(data):
    return hashlib.sha256(data).hexdigest()


WRITE_PROMPT = compare_extra.write_prompt


def write_prompt(file, folder):
    """What executorch/make_prompts.py leaves, without its Python package."""
    text = (REPO / f"prompts/text/{TEXT}.txt").read_text()
    rendered = f"<|im_start|>user\n{text}<|im_end|>\n<|im_start|>assistant\n"
    folder.mkdir()
    (folder / f"{TEXT}.chat.txt").write_text(rendered)
    (folder / "prompts.json").write_text(json.dumps({
        "snapshot": file["tokenizer_directory"], "transformers": "5.0.0", "call": "apply_chat_template(…)",
        "tasks": {TEXT: {"sourceSha256": sha(text.encode()), "renderedSha256": sha(rendered.encode()),
                         "hostPromptTokens": 1355}}}))


class ExtraCompareTest(unittest.TestCase):
    cli = fixtures.CompareTest.cli
    no_local_tools = fixtures.CompareTest.no_local_tools
    printed_command = fixtures.CompareTest.printed_command
    private_campaign = fixtures.CompareTest.private_campaign
    private_record_dir = fixtures.CompareTest.private_record_dir
    queued_capture = fixtures.CompareTest.queued_capture
    write_screen = fixtures.CompareTest.write_screen

    def setUp(self):
        fixtures.CompareTest.setUp(self)
        runners = self.work / "runners"
        runners.mkdir()
        (runners / "llama_main").write_bytes(b"runner")
        env = patch.dict(os.environ, {"ET_MAC_RUNNER_DIR": str(runners), "ET_PAUSE": "30"})
        env.start()
        self.addCleanup(env.stop)
        self.runners = runners
        for name, value in (("has_transformers", lambda: True), ("write_prompt", write_prompt), ("caches", lambda _: GROWING)):
            patched = patch.object(compare_extra, name, value)
            patched.start()
            self.addCleanup(patched.stop)
        self.swift = self.repo / "ios/BenchmarkApp/Sources/Runtimes/CoreAIRuntime.swift"
        self.swift.parent.mkdir(parents=True)
        self.swift.write_text(f'        case "{CORE_ID}": return ("qwen3_toy_gpu", "coreai-pipelined")\n')
        self.tokenizer = b'{"tokenizer": 1}'
        self.checkpoint = self.hub("test/toy", CHECKPOINT)
        self.write(self.checkpoint, {"tokenizer.json": self.tokenizer, "tokenizer_config.json": b"{}"})

    # ------------------------------------------------------------ the files
    def hub(self, repo, revision):
        return compare.hub_cache() / ("models--" + repo.replace("/", "--")) / "snapshots" / revision

    def write(self, folder, files):
        for name, data in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(data)

    def recipe(self, pte=b"pte"):
        return {"pte_sha256": sha(pte), "executorch": "1.5.1", "model_class": "qwen3_0_6b",
                "export_args": {"quantization.qmode": "null", "quantization.pt2e_quantize": "xnnpack_dynamic"},
                "resolved_config_yaml": "export:\n  max_context_length: 2048\n",
                "tokenizer": {"file": "/export/tokenizer.json", "sha256": sha(self.tokenizer)},
                "checkpoint": {"hf_repo": "test/toy", "revision": CHECKPOINT}}

    def executorch_files(self):
        return {f"{STEM}.pte": b"pte", f"{STEM}.recipe.json": json.dumps(self.recipe()).encode()}

    def bundle_files(self):
        return {"metadata.json": self.metadata(), "m.aimodel/main.mlirb": b"weights",
                "m.aimodel/main.hash": bytes.fromhex(sha(b"weights")), "tokenizer/tokenizer.json": b"{}"}

    def metadata(self, context=4096, **more):
        return json.dumps({"assets": {"main": "m.aimodel"}, "language": {"max_context_length": context}, **more}).encode()

    def listed(self, *runtimes, target_set="w8", place=True):
        """The list with a checked file of the runtimes. The files are in the Hub cache unless place is False."""
        data = json.loads(self.list_file.read_text())
        known = json.loads(self.bits_file.read_text())
        model = data["models"][0]
        added = {}
        for runtime in runtimes:
            if runtime == "executorch":
                repo, name, files = f"mlboydaisuke/Qwen3-toy-ExecuTorch-{target_set}", f"{STEM}.pte", self.executorch_files()
                key, more = sha(b"pte"), {"backend": "xnnpack", "recipe": "et1.5.1-xnnpack-dyn8-emb8"}
            else:
                repo, name = f"mlboydaisuke/Qwen3-toy-CoreAI-{target_set}", "bundle"
                files, more = {f"{name}/{part}": blob for part, blob in self.bundle_files().items()}, {}
                key = model_bits.content_key({part: sha(blob) for part, blob in self.bundle_files().items()})
            file = {"runtime": runtime, "repo": repo, "file": name, "sha256": key, "revision": "e" * 40,
                    "bytes": sum(map(len, files.values())), "shards": 1, "answers": {"cpu": {"result": "pass"}},
                    "set": target_set, **more}
            if place:
                self.write(self.hub(repo, file["revision"]), files)
            known[key] = {**self.bits, "format": model_files.FORMATS[runtime], **WHOLE_BITS}
            model["files"].append(file)
            model["sets"].setdefault(target_set, {})[runtime] = [model_list.ref_of(file)]
            added[runtime] = (file, files)
        self.list_file.write_text(json.dumps(data))
        self.bits_file.write_text(json.dumps(known))
        return added

    def rows(self, output):
        return [line for line in output.splitlines() if line.startswith("mac ")]

    def check_plan(self, output, *extra, quick=False, standard=("litert-lm", "llama.cpp"), platform="mac"):
        """One reference, then the files of each task in order, reversed, and in order again."""
        anchor, *rows = [line for line in output.splitlines() if line.startswith(platform + " ")]
        self.assertEqual(anchor, model_list.ANCHORS[platform])
        first = [row.removesuffix(" start=1") for row in rows if row.endswith(" start=1")]
        expected = []
        for task, runtimes in ((TEXT, (*standard, *extra)), (NATIVE, standard)):
            group = [row for row in first if row.split()[3] == task]
            self.assertEqual([row.split()[1] for row in group], list(runtimes))
            for row in group:
                self.assertIn("runs=4", row.split())
            for start, order in enumerate([group] if quick else [group, group[::-1], group], 1):
                expected.extend(f"{row} start={start}" for row in order)
        self.assertEqual(rows, expected)
        return first

    def dry(self, *extra):
        rc, output, error = self.cli("test/toy", "--dry-run", *extra)
        self.assertEqual(rc, 0, error)
        return output

    # ------------------------------------------------------------ which files join
    def test_a_list_with_both_files_adds_them_to_each_text_round(self):
        without = self.check_plan(self.dry())
        self.listed("executorch", "core-ai")
        output = self.dry()
        rows = self.rows(output)
        first = self.check_plan(output, "executorch", "core-ai")
        self.assertEqual([row for row in first if row in without], without)
        self.assertEqual([row for row in first if row not in without], [
            f"mac executorch {ET_ID} {TEXT} runs=4 backend=xnnpack local=1 file={STEM}.pte "
            "recipe=et1.5.1-xnnpack-dyn8-emb8 cooldown=60 context-tokens=2048",
            f"mac core-ai {CORE_ID} {TEXT} runs=4 local=1 cooldown=60 context-tokens=2048"], "they rest like the others")
        self.assertIn(f"executorch: mlboydaisuke/Qwen3-toy-ExecuTorch-w8/{STEM}.pte (w8; body 8", output)
        self.assertIn("core-ai: mlboydaisuke/Qwen3-toy-CoreAI-w8/bundle (w8; body 8", output)
        matrix = self.work / "both.cells"
        matrix.write_text("\n".join(rows) + "\n")
        self.assertEqual(validate_cells.validate_file(matrix, require_anchor=True)[0], [])
        command = " ".join(self.printed_command(output, "Queue"))
        for name in ("ET_MODEL_DIR=", "BENCH_EXTRA_RECIPES=", "BENCH_COREAI_MODELS_DIR="):
            self.assertIn(name, command)

    def test_quick_starts_each_file_once_on_its_tasks(self):
        self.listed("executorch", "core-ai")
        self.check_plan(self.dry("--quick"), "executorch", "core-ai", quick=True)

    def test_a_list_with_one_file_adds_its_row_and_does_not_name_the_other(self):
        self.listed("core-ai")
        output = self.dry()
        self.check_plan(output, "core-ai")
        self.assertNotIn("executorch", output.lower())
        self.assertNotIn("ET_MODEL_DIR", output)

    def test_a_list_with_neither_file_says_nothing_of_them(self):
        output = self.dry().lower()
        for word in ("executorch", "core-ai", "coreai", "core ai", "et_model_dir", "left out"):
            self.assertNotIn(word, output)

    def test_a_file_of_other_bits_or_without_a_passed_check_does_not_join(self):
        self.listed("executorch", target_set="w4")
        added = self.listed("core-ai")
        data = json.loads(self.list_file.read_text())
        data["models"][0]["files"][-1]["answers"] = {"cpu": {"result": "fail"}}
        self.list_file.write_text(json.dumps(data))
        self.check_plan(self.dry())
        # An entry whose bits were read as another set stops the plan, as for the other runtimes.
        data["models"][0]["files"][-1]["answers"] = {"cpu": {"result": "pass"}}
        self.list_file.write_text(json.dumps(data))
        known = json.loads(self.bits_file.read_text())
        bits = known[added["core-ai"][0]["sha256"]]
        bits["groups"]["body"] = {**bits["groups"]["body"], "width": "4", "widths": {"4": 1.0}}
        self.bits_file.write_text(json.dumps(known))
        rc, _, error = self.cli("test/toy", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertIn("stored read bits do not match w8/core-ai", error)

    def test_a_listed_file_this_mac_cannot_run_is_left_out_with_its_reason(self):
        self.listed("executorch", "core-ai", place=False)

        def reasons():
            output = self.dry()
            self.check_plan(output)
            return {line.split(":")[0]: line for line in output.splitlines() if " left out: " in line}

        (self.runners / "llama_main").rename(self.runners / "other")
        self.swift.write_text("")
        found = reasons()
        self.assertEqual(set(found), {"executorch", "core-ai"})
        self.assertIn(f"its program is not here: {self.runners}/llama_main (docs/executorch-arm-v1.md", found["executorch"])
        self.assertIn(f"the benchmark program does not know this model at these bits ({CORE_ID})", found["core-ai"])
        # Nothing of a file that is left out is missing, so the comparison of the others goes on.
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 0, error)
        (self.runners / "other").rename(self.runners / "llama_main")
        with patch.object(compare_extra, "has_transformers", return_value=False):
            self.assertIn("the Python package transformers, which writes its prompt, is not here", reasons()["executorch"])
        data = json.loads(self.list_file.read_text())
        file = next(f for f in data["models"][0]["files"] if f["runtime"] == "executorch")
        file["bytes"] = 50_000_000_000
        self.list_file.write_text(json.dumps(data))
        self.assertIn("its file has 50.0 GB, and this Mac takes files up to 40.0 GB", reasons()["executorch"])

    def test_the_limit_of_a_mac_without_a_queue_is_a_share_of_its_memory(self):
        self.no_local_tools()
        with patch.object(compare.sys, "platform", "darwin"):
            self.assertEqual(compare.size_limit({"max_file_bytes": 1}, None), 0.6 * 64_000_000_000)
        with patch.object(compare.sys, "platform", "linux"):
            self.assertEqual(compare.size_limit({"max_file_bytes": 1}, None), float("inf"))
        self.assertEqual(compare.size_limit({"max_file_bytes": 1}, self.queue), 1)

    def test_a_model_family_without_a_repeating_runner(self):
        file = {"runtime": "executorch", "backend": "xnnpack", "bytes": 1, "ref": "x"}
        for name, reason in (("gemma-4-E2B-it-ET1.5.1.pte", "has no warm-up"), ("lfm3.pte", "none of its programs here")):
            self.assertIn(reason, compare_extra.cannot_run({**file, "file": name}, self.model, 10))

    # ------------------------------------------------------------ --file
    def own_files(self):
        pte = self.work / f"{STEM}.pte"
        self.write(self.work, self.executorch_files())
        bundle = self.work / "own-bundle"
        self.write(bundle, self.bundle_files())
        read = model_bits.read_model

        def read_model(path, *more, **_config):
            runtime = {".pte": "executorch"}.get(Path(path).suffix, "core-ai" if Path(path) == bundle else None)
            return {**self.bits, "format": model_files.FORMATS[runtime], **WHOLE_BITS} if runtime else read(path, *more)

        patched = patch.object(model_bits, "read_model", side_effect=read_model)
        patched.start()
        self.addCleanup(patched.stop)
        model = json.loads(self.list_file.read_text())
        model["models"][0]["base"] = "test/Qwen3-toy"
        self.list_file.write_text(json.dumps(model))
        return pte, bundle

    def test_own_files(self):
        pte, bundle = self.own_files()
        rc, output, error = self.cli("test/Qwen3-toy", "--dry-run", "--file", f"executorch={pte}", "--file", f"core-ai={bundle}")
        self.assertEqual(rc, 0, error)
        rows = self.rows(output)
        first = self.check_plan(output, "executorch", "core-ai")
        self.assertRegex("\n".join(first), rf"mac executorch local/\S+-mac-executorch-ctx2048 {TEXT} runs=4 backend=xnnpack "
                                          rf"local=1 file={STEM}\.pte recipe=et1\.5\.1-xnnpack-dyn8-emb8 cooldown=60 context-tokens=2048\n")
        self.assertIn(f"mac core-ai {CORE_ID} {TEXT} runs=4 local=1 cooldown=60 context-tokens=2048", first)
        self.assertIn(f"executorch: {pte} (w8; ", output)
        self.assertNotIn("--released-only", output)
        matrix = self.work / "own.cells"
        matrix.write_text("\n".join(rows) + "\n")
        self.assertEqual(validate_cells.validate_file(matrix, require_anchor=True)[0], [])

    def test_a_name_that_nobody_lists(self):
        """All files are the reader's own. The benchmark program knows no Core AI model of that name."""
        pte, bundle = self.own_files()
        mine = self.work / "mine.gguf"
        fixtures.gguf(mine, self.tensors)
        for name in ("myteam/MyModel", "MyModel"):
            rc, output, error = self.cli(name, "--dry-run", "--file", f"llama.cpp={mine}", "--file", f"executorch={pte}")
            self.assertEqual(rc, 0, error)
            self.check_plan(output, "executorch", standard=["llama.cpp"])
            rc, _, error = self.cli(name, "--dry-run", "--file", f"llama.cpp={mine}", "--file", f"core-ai={bundle}")
            self.assertEqual(rc, 2)
            self.assertIn("the benchmark program does not know this model at these bits (core-ai/", error)

    def test_the_bits_read_by_a_comparison_count_in_the_order(self):
        """No list names a file of one's own or one just found on the Hub, so models/file-bits.json has no entry for it."""
        known = next(entry for entry in render_leaderboard._known_bits()[0].values() if entry["read_from"].endswith("/Qwen3-1.7B-Q8_0.gguf"))
        sha = hashlib.sha256(b"an own file").hexdigest()
        own, listed = {"model_sha256": sha}, next(s for s, entry in render_leaderboard._known_bits()[0].items() if entry is known)
        self.assertIsNone(render_leaderboard.bits_apart(own, {"model_sha256": listed}))
        file = {"runtime": "core-ai", "model_id": CORE_ID, "sha256": sha, "ref": "/own",
                "bits": {name: value for name, value in known.items() if name != "read_from"}}
        with patch.dict(render_leaderboard.READ_HERE, clear=True):
            for more, apart, words in (({"bits": None}, None, "bits not known"), ({}, [], "body 8, output 8, embedding 8 bits"),
                                       ({"local": "/own"}, [], "body 8, output 8, embedding 8 bits")):
                render_leaderboard.READ_HERE.clear()
                self.assertEqual(list(compare.comparison_rows(self.work, {"set": "w8", "files": [{**file, **more}]}, {})), [])
                self.assertEqual(render_leaderboard.bits_apart(own, {"model_sha256": listed}), apart)
                self.assertEqual(render_leaderboard.bits_words(own), words)

    def test_the_recipes_of_our_own_exports_say_what_the_rows_say(self):
        """scripts/executorch/recipes: how the .pte files behind the stored numbers were made, for a reader who wants to repeat one."""
        recipes = {path.name: json.loads(path.read_text(encoding="utf-8")) for path in (REPO / "scripts/executorch/recipes").iterdir()}
        rows = {tuple(re.findall(r" (?:file|recipe)=(\S+)", line)) for path in (REPO / "matrices").glob("*.cells")
                for line in path.read_text(encoding="utf-8").splitlines() if " executorch " in line and ".pte" in line}
        for name, recipe in recipes.items():
            with self.subTest(name=name):
                pte = name.replace(".recipe.json", ".pte")
                self.assertEqual(recipe["pte"], f"<out>/{pte}")
                self.assertRegex(recipe["pte_sha256"], "^[0-9a-f]{64}$")
                self.assertRegex(recipe["checkpoint"]["revision"], "^[0-9a-f]{40}$")
                self.assertNotRegex(json.dumps(recipe), "/(Users|Volumes|home|private)/")
                aliases = {row[1] for row in rows if row[0] == pte}
                self.assertEqual(len(aliases), 1)
                self.assertEqual(compare_extra.parsers.executorch_recipe_problems(*aliases, recipe), [])
                self.assertEqual(compare_extra.parsers.executorch_context_tokens(recipe)[0], 2048)
        self.assertGreaterEqual(len(recipes), 7)

    def test_own_file_that_cannot_run_or_has_other_bits_is_refused(self):
        pte, bundle = self.own_files()
        self.swift.write_text("")
        rc, _, error = self.cli("test/Qwen3-toy", "--dry-run", "--file", f"core-ai={bundle}")
        self.assertEqual(rc, 2)
        self.assertIn(f"{bundle}: the benchmark program does not know this model at these bits ({CORE_ID})", error)
        for runtime, path in (("executorch", pte), ("core-ai", bundle)):
            rc, _, error = self.cli("test/Qwen3-toy", "--set", "w4", "--dry-run", "--file", f"{runtime}={path}")
            self.assertEqual(rc, 2)
            self.assertIn(f"{compare_screen.NAMES[runtime]}: {path} holds ", error)
            self.assertIn("Use --set w8 for this file.", error)
        rc, _, error = self.cli("test/Qwen3-toy", "--dry-run", "--file", f"core-ai={pte}")
        self.assertEqual(rc, 2)
        self.assertIn("core-ai: expected coreai, read pte", error)
        (self.work / f"{STEM}.recipe.json").write_text(json.dumps(self.recipe(b"another export")))
        rc, _, error = self.cli("test/Qwen3-toy", "--dry-run", "--file", f"executorch={pte}")
        self.assertEqual(rc, 2)
        self.assertIn("recipe does not describe this .pte", error)

    def test_an_own_file_for_another_context_length_is_refused(self):
        pte, bundle = self.own_files()
        for context, words in ((1024, "it was exported for a context of 1,024 tokens"),
                               (None, "it does not say for which context length it was exported")):
            (bundle / "metadata.json").write_bytes(self.metadata(context))
            rc, _, error = self.cli("test/Qwen3-toy", "--dry-run", "--file", f"core-ai={bundle}")
            self.assertEqual((rc, error), (2, f"compare: {bundle}: {words}, and this comparison gives every runtime 2,048\n"))
        # a run of 2026-12-23 measured the other files for 15 minutes before the engine refused such a one
        for context, caches, words in ((2048, FIXED, FIXED_WORDS), (2048, GROWING, None), (4096, GROWING[:1] + FIXED[:1], FIXED_WORDS), (4096, [], FIXED_WORDS),
                                       (4096, GROWING + [()], None), (4096, [()], FIXED_WORDS)):
            (bundle / "metadata.json").write_bytes(self.metadata(context))
            with self.subTest(context=context, caches=caches), patch.object(compare_extra, "caches", lambda _: caches):
                rc, _, error = self.cli("test/Qwen3-toy", "--dry-run", "--file", f"core-ai={bundle}")
                self.assertEqual((rc, error), (2, f"compare: {bundle}: {words}\n") if words else (0, ""))
        (self.work / f"{STEM}.recipe.json").write_text(json.dumps(
            {**self.recipe(), "resolved_config_yaml": "export:\n  max_context_length: 4096\n"}))
        rc, _, error = self.cli("test/Qwen3-toy", "--dry-run", "--file", f"executorch={pte}")
        self.assertEqual((rc, error), (2, "compare: the tracked rows need an ExecuTorch export with context 2048\n"))

    def test_a_listed_file_with_caches_of_a_fixed_size_is_left_out_once_it_is_here(self):
        why = FIXED_WORDS
        patched = patch.object(compare_extra, "caches", lambda _: FIXED)
        patched.start()
        self.addCleanup(patched.stop)
        _, files = self.listed("executorch", "core-ai", place=False)["core-ai"]
        core_ai, pte = self.listed_file("core-ai"), self.listed_file("executorch")
        everything = {(core_ai["repo"], core_ai["revision"]): files, (pte["repo"], pte["revision"]): self.executorch_files(),
                      ("test/toy", CHECKPOINT): {"tokenizer.json": self.tokenizer, "tokenizer_config.json": b"{}"}}
        self.check_plan(self.dry(), "executorch", "core-ai")  # the cache shape is unknown before the download
        with self.hub_with(everything):
            rc, output, error = self.cli("test/toy", "--fetch", "--verbose")
        self.assertEqual((rc, error), (0, ""))
        self.assertIn(f"Dropped core-ai {core_ai['repo']}/bundle: {why}\n", output)
        output = self.dry()
        self.assertNotIn("mac core-ai ", output)
        self.check_plan(output, "executorch")
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, _, error = self.cli("test/toy", "--private")
        self.assertEqual(rc, 0, error)
        manifest = json.loads((self.private_record_dir() / "compare.json").read_text())
        self.assertNotIn("core-ai", {file["runtime"] for file in manifest["files"]})
        self.assertEqual(manifest["dropped"], [{"runtime": "core-ai", "ref": f"{core_ai['repo']}/bundle", "reason": why}])
        self.no_local_tools()
        self.assertIn(f"\n  Core AI is left out: {why}\n", self.dry())
        rc, output, error = self.cli("test/toy", "--fetch")
        self.assertEqual((rc, error), (0, ""))
        self.assertIn(f"\nCore AI is left out of the measurement: {why}.\n", output)

    def test_own_file_of_another_model_is_refused(self):
        """The same bits, but the groups hold another number of weights: a file of another model, or one that lacks a part."""
        pte, bundle = self.own_files()
        read = model_bits.read_model.side_effect

        def larger(path, *more, **_config):
            bits = read(path, *more)
            if Path(path) == pte:
                body = bits["groups"]["body"]
                bits = {**bits, "groups": {**bits["groups"], "body": {**body, "weights": 2 * body["weights"]}}}
            return bits

        model_bits.read_model.side_effect = larger
        for others in ([], ["--file", f"core-ai={bundle}"]):
            rc, _, error = self.cli("test/Qwen3-toy", "--dry-run", "--file", f"executorch={pte}", *others)
            self.assertEqual(rc, 2)
            self.assertRegex(error, rf"{pte} and \S+ have different weight group sizes")

    def test_a_listed_pte_with_other_content_is_not_measured(self):
        file, files = self.listed("executorch")["executorch"]
        folder = self.hub(file["repo"], file["revision"])
        for name, data in ((f"{STEM}.pte", b"ptx"), (f"{STEM}.recipe.json", json.dumps(self.recipe(b"ptx")).encode())):
            with self.subTest(name), patch.object(compare, "submit_queue") as submit:
                self.write(folder, {**files, name: data})
                rc, _, error = self.cli("test/toy")
                self.assertEqual(rc, 2)
                self.assertIn(f"missing or incomplete model inputs:\n  executorch {ET_ID} (", error)
                submit.assert_not_called()

    def test_another_tokenizer_than_the_file_was_exported_with_is_not_used(self):
        self.listed("executorch")
        other = b'{"tokenizer": 2}'
        (self.checkpoint / "tokenizer.json").write_bytes(other)
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 2)
        self.assertIn(f"missing or incomplete model inputs:\n  executorch {ET_ID} (", error)
        submit.assert_not_called()
        for content, code in ((other, 2), (self.tokenizer, 0)):  # the Hub has the same wrong one, then the right one
            with self.hub_with({("test/toy", CHECKPOINT): {"tokenizer.json": content, "tokenizer_config.json": b"{}"}}):
                rc, _, error = self.cli("test/toy", "--fetch")
            self.assertEqual(rc, code, error)
            self.assertEqual(error, "compare: model inputs remain incomplete after fetching\n" if code else "")
        self.assertEqual((self.checkpoint / "tokenizer.json").read_bytes(), self.tokenizer)

    def test_own_executorch_file_is_read_without_the_hub_once_its_checkpoint_is_fetched(self):
        pte, _ = self.own_files()
        config = self.checkpoint / "config.json"
        config.write_text('{"model_type": "toy"}')
        for given in ({"config": {"model_type": "toy"}}, {}):
            model_bits.read_model.reset_mock()
            rc, _, error = self.cli("test/Qwen3-toy", "--dry-run", "--file", f"executorch={pte}")
            self.assertEqual(rc, 0, error)
            self.assertEqual([call.kwargs for call in model_bits.read_model.call_args_list if call.args == (str(pte),)], [given])
            config.unlink(missing_ok=True)

    def test_own_core_ai_file_is_read_without_the_hub_once_its_model_is_in_the_cache(self):
        _, bundle = self.own_files()
        (bundle / "metadata.json").write_bytes(self.metadata(source={"hf_model_id": "test/toy"}))
        refs = self.checkpoint.parents[1] / "refs"
        refs.mkdir(exist_ok=True)
        (refs / "main").write_text(CHECKPOINT)
        config = self.checkpoint / "config.json"
        config.write_text('{"model_type": "toy"}')
        for given in ({"config": {"model_type": "toy"}}, {}):
            model_bits.read_model.reset_mock()
            rc, _, error = self.cli("test/Qwen3-toy", "--dry-run", "--file", f"core-ai={bundle}")
            self.assertEqual(rc, 0, error)
            self.assertEqual([call.kwargs for call in model_bits.read_model.call_args_list if call.args == (str(bundle),)],
                             [given])
            config.unlink(missing_ok=True)

    def test_own_executorch_file_asks_for_the_tokenizer_of_its_checkpoint(self):
        pte, _ = self.own_files()
        shutil.rmtree(self.checkpoint)
        rc, _, error = self.cli("test/Qwen3-toy", "--file", f"executorch={pte}")
        self.assertEqual(rc, 2)
        self.assertRegex(error, rf"missing or incomplete model inputs:\n  executorch \S+ \({pte}\)\nRun .* --fetch")
        with self.hub_with({("test/toy", CHECKPOINT): {"tokenizer.json": self.tokenizer, "tokenizer_config.json": b"{}",
                                                       "model.safetensors": b"not wanted"}}) as opened:
            rc, output, error = self.cli("test/Qwen3-toy", "--file", f"executorch={pte}", "--fetch")
        self.assertEqual(rc, 0, error)
        self.assertIn(f"Fetching the tokenizer for {pte}", output)
        self.assertEqual(sorted(url.rsplit("/", 1)[1] for url in opened), ["tokenizer.json", "tokenizer_config.json"])

    # ------------------------------------------------------------ --fetch
    @contextlib.contextmanager
    def hub_with(self, repos):
        """A Hub of {(repo, revision): {name: bytes}}; yields the URLs opened."""
        opened = []

        def open_hub(url, headers=None):
            opened.append(url)
            repo, rest = url.removeprefix(model_bits.HUB + "/").split("/resolve/")
            revision, name = rest.split("/", 1)
            return io.BytesIO(repos[repo, revision][name])

        def hub_files(repo, revision="main"):
            return revision, {name: {"size": len(data), "sha256": None if name.endswith(".json") else sha(data)}
                              for name, data in repos[repo, revision].items()}

        with patch.object(model_bits, "open_hub", side_effect=open_hub), \
                patch.object(model_bits, "hub_files", side_effect=hub_files):
            yield opened

    def test_missing_files_have_the_same_message_and_fetch_gets_them(self):
        added = self.listed("executorch", "core-ai", place=False)
        shutil.rmtree(self.checkpoint)
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 2)
        submit.assert_not_called()
        self.assertIn(f"missing or incomplete model inputs:\n  executorch {ET_ID} (mlboydaisuke/Qwen3-toy-ExecuTorch-w8/{STEM}.pte)"
                      f"\n  core-ai {CORE_ID} (mlboydaisuke/Qwen3-toy-CoreAI-w8/bundle)\nRun ", error)
        repos = {(file["repo"], file["revision"]): {**files, "README.md": b"x"} for file, files in added.values()}
        repos["test/toy", CHECKPOINT] = {"tokenizer.json": self.tokenizer, "tokenizer_config.json": b"{}",
                                         "chat_template.jinja": b"{{ x }}", "model.safetensors": b"not wanted"}
        broken = {**repos, (added["core-ai"][0]["repo"], "e" * 40): {
            **added["core-ai"][1], "bundle/m.aimodel/main.mlirb": b"other bytes"}}
        with self.hub_with(broken):
            rc, _, error = self.cli("test/toy", "--fetch")
        self.assertEqual(rc, 2)
        self.assertIn("fetched model is incomplete or does not match selected content", error)
        with self.hub_with(repos) as opened:
            rc, output, error = self.cli("test/toy", "--fetch")
        self.assertEqual(rc, 0, error)
        self.assertIn("All model inputs are local.", output)
        names = {url.rsplit("/", 1)[1] for url in opened}
        self.assertFalse(names & {"README.md", "model.safetensors"})
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 0, error)

    # ------------------------------------------------------------ staging and the run
    def test_staged_inputs_are_what_the_two_runners_look_for(self):
        self.listed("executorch", "core-ai")
        env, args = self.queued_capture()
        more = dict(part.split("=", 1) for part in self.printed_command(self.dry(), "Queue") if part.startswith("ET_"))
        self.assertEqual((sorted(more), more["ET_MAC_RUNNER_DIR"]),
                         (["ET_LAUNCH_PER_RUN", "ET_MAC_RUNNER_DIR", "ET_MODEL_DIR", "ET_PAUSE"], str(self.runners)))
        models = Path(env["BENCH_MODELS_DIR"])
        self.assertEqual(json.loads(Path(env["BENCH_EXTRA_RECIPES"]).read_text())["et1.5.1-xnnpack-dyn8-emb8"]["label"],
                         compare.bit_label(self.bits))
        bundle = Path(env["BENCH_COREAI_MODELS_DIR"]) / "qwen3_toy_gpu"
        self.assertEqual({p.relative_to(bundle).as_posix() for p in bundle.rglob("*") if p.is_file()}, set(self.bundle_files()))
        staged = Path(env["BENCH_EXTRA_RECIPES"]).parent
        self.assertEqual({p.name for p in staged.iterdir()},
                         {f"{STEM}.pte", f"{STEM}.recipe.json", f"{STEM}.prompts", "tokenizer.json", "recipes.json"})
        done = subprocess.run(["bash", str(run_mac_matrix.RUNNER), "run", args[0], "--dry-run"], capture_output=True, text=True,
                              env={**{k: v for k, v in os.environ.items() if not k.startswith("ET_")}, **env, **more,
                                   "ET_MODEL_DIR": str(staged), "YS_BIN": str(self.stand_in),
                                   "CAMPAIGN": self.private_record_dir().name})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("run --runtime core-ai --model-id " + CORE_ID, done.stdout)
        launches = [json.loads(line) for line in done.stdout.splitlines() if line.startswith('{"run"')]
        self.assertEqual([(launch["run"], launch["regime"]) for launch in launches],
                         [(1, "cold"), (2, "warm"), (3, "warm"), (4, "warm")] * 3)
        self.assertTrue(all(str(models) in launch["command"] for launch in launches))
        self.assertTrue(all(str(self.runners / "llama_main") in launch["command"] for launch in launches))
        # A folder that has the program for several passes in one process needs no such setting.
        (self.runners / "et_llama_passes").write_bytes(b"passes")
        self.assertEqual(compare_extra.launch_per_run([{"runtime": "executorch", "backend": "xnnpack"}]), {})
        # A queued launch that is tried again stages from the plan's own sources, under the run's Hub cache.
        execute = fixtures.Mock(return_value=7)
        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": execute}):
            for _ in range(2):
                self.assertEqual(run_mac_matrix.main(args), 7)
                self.assertFalse(models.exists())
        self.assertEqual(execute.call_count, 2)

    # ------------------------------------------------------------ the copy macOS compiles of a Core AI model
    def compiled_copy(self):
        return self.home / "Library/Caches/coreai-cache/26A1/yardstick" / sha(b"weights")

    def capture_that_compiles(self, end):
        """A run in which macOS leaves its compiled copy, and which ends as `end` does -> its exit code."""
        self.listed("core-ai")
        env, args = self.queued_capture()

        def execute(*_):
            self.write(self.compiled_copy(), {"6C51/model.aimodelx/main-this.odix": b"compiled"})
            return end()

        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": execute}), \
                patch.object(bench_setup, "output", return_value="26A1") as output:
            try:
                return run_mac_matrix.main(args)
            finally:
                output.assert_called_once_with(["sw_vers", "-buildVersion"])

    def test_a_run_removes_the_compiled_copy_it_made(self):
        beside = self.compiled_copy().with_name("0" * 64)
        self.write(beside, {"model": b"somebody else's"})
        self.assertEqual(self.capture_that_compiles(lambda: 7), 7)
        self.assertEqual(list(self.compiled_copy().parent.iterdir()), [beside])

    def test_a_stopped_run_removes_the_compiled_copy_too(self):
        def stop():
            raise SystemExit(143)

        with self.assertRaises(SystemExit):
            self.capture_that_compiles(stop)
        self.assertFalse(self.compiled_copy().exists())

    def test_a_compiled_copy_that_was_there_before_stays(self):
        self.write(self.compiled_copy(), {"6C51/model.aimodelx/main-this.odix": b"earlier"})
        self.assertEqual(self.capture_that_compiles(lambda: 7), 7)
        self.assertTrue(self.compiled_copy().is_dir())

    def test_a_compiled_copy_that_cannot_be_removed_is_named(self):
        with patch.object(run_mac_matrix.shutil, "rmtree"), contextlib.redirect_stderr(io.StringIO()) as error:
            self.write(self.compiled_copy(), {"model": b"x"})
            self.assertEqual(run_mac_matrix.remove_compiled([self.compiled_copy(), self.home / "none"]), [self.compiled_copy()])
        self.assertEqual(error.getvalue(), "")

    def test_the_foreground_run_removes_a_copy_its_runner_left(self):
        """The runner was killed, so its own ending did not run."""
        self.no_local_tools()
        self.listed("core-ai")

        def killed(*_):
            self.write(self.compiled_copy(), {"model": b"x"})
            return 137

        with patch.object(compare.sys, "platform", "darwin"), patch.object(compare, "run_direct", side_effect=killed), \
                patch.object(bench_setup, "output", side_effect=lambda command: "26A1" if command[0] == "sw_vers" else None):
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 137, error)
        self.assertEqual(list(self.compiled_copy().parent.iterdir()), [])

    def test_the_disk_line_and_the_disk_check_count_the_compiled_copy(self):
        core_ai, litert = {"runtime": "core-ai", "bytes": 2_000_000_000}, {"runtime": "litert-lm", "bytes": 1_000_000_000}
        self.assertEqual(compare.compiled_need([core_ai, litert]), 2_100_000_000)
        self.assertIn(" macOS compiles the Core AI model into a copy of about 2.1 GB in ~/Library/Caches/coreai-cache. The run "
                      "removes the copy it made.", compare.disk_line([core_ai, litert]))
        self.assertNotIn("Core AI", compare.disk_line([litert]))
        with patch.object(compare.mac_program, "temporary_folder", return_value=str(self.work)):
            both = compare.SPARE_BYTES + compare.compiled_need([core_ai]) + compare.cache_need([litert])[1]
            for free, files, words in ((both, [core_ai, litert], None), (both - 1, [litert], None), (both - 1, [core_ai], None),
                                       (both - 1, [core_ai, litert], "LiteRT-LM writes up to about 1.3 GB of caches while it "
                                        "runs, macOS compiles the Core AI model into a copy of about 2.1 GB, and "),
                                       (compare.SPARE_BYTES, [core_ai], "macOS compiles the Core AI model into a copy of about "
                                        "2.1 GB, and ")):
                with patch.object(compare.shutil, "disk_usage", return_value=fixtures.Mock(free=free)):
                    if words is None:
                        compare.require_disk(files)
                    else:
                        with self.assertRaisesRegex(ValueError, f"free. {re.escape(words)}"):
                            compare.require_disk(files)

    def test_the_prompt_follows_the_thinking_switch_of_the_model_list(self):
        package = self.work / "python/transformers"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text(
            "__version__ = '0'\nclass AutoTokenizer:\n    @classmethod\n    def from_pretrained(cls, *a, **k): return cls()\n"
            "    def apply_chat_template(self, m, tokenize, add_generation_prompt, **more):\n"
            "        return repr(sorted(more.items())) + m[0]['content']\n"
            "    def __call__(self, text, **k): return {'input_ids': text.split()}\n")
        for thinking, passed, said in ((None, "[]", "template defaults"),
                                       (False, "[('enable_thinking', False)]", "template enable_thinking=False"),
                                       (True, "[('enable_thinking', True)]", "template enable_thinking=True")):
            folder = self.work / f"prompts-{thinking}"
            with patch.dict(os.environ, {"PYTHONPATH": str(package.parent)}):
                WRITE_PROMPT({"ref": "x", "thinking": thinking, "tokenizer_directory": str(self.checkpoint)}, folder)
            self.assertTrue((folder / f"{TEXT}.chat.txt").read_text().startswith(passed))
            fields = compare_extra.parsers.executorch_record_fields(
                defaultdict(str, runner="llama_main", metrics={}, log={}, flags=[]),
                defaultdict(str, promptManifest=json.loads((folder / "prompts.json").read_text()), contextTokens=2048), 256)
            self.assertIn(said, json.dumps(fields))

    def test_inputs_the_runner_refuses_stop_the_plan(self):
        self.listed("executorch")
        with patch.object(compare_extra, "write_prompt", lambda file, folder: folder.mkdir()), \
                patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--private")
        self.assertEqual(rc, 2)
        self.assertIn(f"{TEXT}.chat.txt is not rendered", error)
        submit.assert_not_called()

    def test_the_time_estimate_knows_the_first_load_and_the_pauses(self):
        def hold(output):
            return int(re.search(r"Hold-max: (\d+)s", output)[1])

        plain = hold(self.dry())
        self.listed("core-ai")
        output = self.dry()
        self.assertEqual(output.count("+ up to 720s for the first load, which compiles the model and is not counted"), 1)
        self.assertGreaterEqual(hold(output) - plain, 720)
        raw = self.repo / "results/raw/2026-12-01-x-mac"
        raw.mkdir(parents=True)
        (raw / "et.jsonl").write_text("".join(json.dumps({
            "id": f"r{i}", "runtime": "executorch-xnnpack", "task": TEXT, "model": {"id": "own-export/other-ctx2048"},
            "device": {"systemName": "macOS", "modelIdentifier": "Mac16,9"}, "conditions": {"launchWallSeconds": 12.0},
            "metrics": {"loadTimeSeconds": 1.0, "decodeTokensPerSecond": 9, "generatedTokenCount": 2,
                        "firstTokenLatencyMS": 5}}) + "\n" for i in range(3)))
        self.listed("executorch")
        self.assertIn(f"Hold estimate executorch {ET_ID} {TEXT}: 4 x (12s + 38s) (history)", self.dry())

    def runtime_rows(self, plan, runtime):
        cells = self.work / f"{runtime}.cells"
        cells.write_text("".join(line for line in Path(plan).read_text().splitlines(True) if line.startswith(f"mac {runtime} ")))
        return cells

    def shell_run(self, cells, campaign, env, dry=False):
        """bench_matrix_mac.sh over the rows, with stand-in programs -> (the finished process, its records' folder)."""
        tools = self.work / "tools-on-path"
        tools.mkdir(exist_ok=True)
        for name in ("ps", "pgrep"):  # the runner's look at other heavy programs is no part of these tests
            (tools / name).write_text("#!/bin/sh\necho S idle\n")
            (tools / name).chmod(0o755)
        # nor is the rest of 60 s that a list gives its rows
        (tools / "sleep").write_text('#!/bin/sh\n[ "$1" = 60 ] || exec /bin/sleep "$@"\n')
        (tools / "sleep").chmod(0o755)
        root = self.private / campaign / "raw"
        root.mkdir(parents=True, exist_ok=True)
        return subprocess.run(
            ["bash", str(run_mac_matrix.RUNNER), "run", str(cells), *(["--dry-run"] if dry else [])], capture_output=True, text=True,
            env={**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "CAMPAIGN": campaign, "BASE_COOLDOWN": "0",
                 "BENCH_LEG_MARK": "0", "ET_PAUSE": "0", **env, "BENCH_RAW_ROOT": str(root)}), root / campaign

    def test_executorch_matrix_passes_the_row_thread_count(self):
        self.listed("executorch")
        env, args = self.queued_capture()
        cells, calls = self.runtime_rows(args[0], "executorch"), self.work / "calls"
        row = cells.read_text().splitlines()[0]
        python = self.work / "et-python"
        python.write_text(f'#!/bin/sh\necho "$@" >> {calls}\n')
        python.chmod(0o755)
        env = {**env, "ET_PYTHON": str(python), "YS_BIN": str(python)}
        for dry in (False, True):
            with self.subTest(dry=dry):
                commands = []
                for option in ("", " threads=8"):
                    cells.write_text(row + option + "\n")
                    calls.write_text("")
                    done, _ = self.shell_run(cells, "2026-12-01-compare-a-mac", env, dry=dry)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    command, = (line.split() for line in calls.read_text().splitlines() if "executorch_mac.py" in line)
                    commands.append(command)
                plain, named = commands
                self.assertNotIn("--cpu-threads", plain)
                i = named.index("--cpu-threads")
                self.assertEqual(named[i + 1], "8")
                self.assertEqual(named[:i] + named[i + 2:], plain)

    def test_threads_are_a_setting_of_mac_executorch_xnnpack(self):
        cells = self.work / "threads.cells"
        row = f"mac executorch {ET_ID} short-chat backend=xnnpack local=1 file={STEM}.pte recipe=et1.5.1-xnnpack-dyn8-emb8"

        def errors(*lines):
            cells.write_text("\n".join(lines) + "\n")
            return validate_cells.validate_file(cells)[0]

        for count in (1, 8, 32):
            self.assertEqual(errors(f"{row} threads={count}"), [])
        self.assertIn("duplicate cell", errors(row, row + " threads=8")[0])
        for option in ("threads=", "threads=0", "threads=-1", "threads=8.5", "threads=eight", "threads=33", "threads=²"):
            with self.subTest(option=option):
                self.assertTrue(any("whole number from 1 to 32" in why for why in errors(f"{row} {option}")))
        for wrong in ("mac llama.cpp test/toy short-chat", row.replace("xnnpack ", "mlx "), row.replace("xnnpack ", "coreml ")):
            with self.subTest(row=wrong):
                self.assertTrue(any("Mac ExecuTorch rows with backend=xnnpack" in why for why in errors(wrong + " threads=8")))
        self.assertTrue(any("threads-prompt=" in why for why in errors(row + " threads=8 threads-prompt=4")))

    def test_executorch_records_go_nowhere_but_into_the_comparison_s_own_folder(self):
        self.listed("executorch")
        env, args = self.queued_capture()
        cells, calls = self.runtime_rows(args[0], "executorch"), self.work / "calls"
        python = self.work / "et-python"
        python.write_text(f'#!/bin/sh\necho "$@" >> {calls}\n')
        python.chmod(0o755)
        env = {**env, "ET_PYTHON": str(python), "YS_BIN": str(python)}
        campaign = "2026-12-01-compare-a-mac"
        done, records = self.shell_run(cells, campaign, env)
        self.assertEqual(done.returncode, 0, done.stderr)
        rows = [found.groups()[:3] for line in done.stdout.splitlines() if (found := compare_screen.STARTED.match(line))]
        self.assertEqual(rows, [("executorch", ET_ID, TEXT)] * 3)
        commands = [line.split() for line in calls.read_text().splitlines() if "executorch_mac.py" in line]
        outputs = [Path(command[command.index("--output") + 1]) for command in commands]
        self.assertEqual([path.parent for path in outputs], [records] * 3)
        self.assertEqual([path.stem.split("_")[-2] for path in outputs], ["start1", "start2", "start3"])
        calls.unlink()
        outside = self.work / "outside.jsonl"
        outputs[0].symlink_to(outside)
        done, _ = self.shell_run(cells, campaign, env)
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn("private write outside comparison cache", done.stderr)
        self.assertFalse(calls.exists() and "executorch_mac.py" in calls.read_text())
        self.assertFalse(outside.exists())

    def test_the_shell_runner_loads_a_core_ai_model_once_before_its_runs(self):
        self.listed("core-ai")
        env, args = self.queued_capture()
        calls = self.work / "calls"
        program = self.work / "yardstick"
        program.write_text(f"""#!{sys.executable}
import json, sys
with open({str(calls)!r}, "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit("--runtime" in sys.argv and "core-ai" in sys.argv and "--runs" in sys.argv
         and sys.argv[sys.argv.index("--runs") + 1] == "1" and {str(self.work / 'fail')!r} in __import__("glob").glob({str(self.work / 'fail')!r}))
""")
        program.chmod(0o755)
        cells = self.runtime_rows(args[0], "core-ai")

        def run(campaign, **more):
            calls.write_text("")
            done, records = self.shell_run(cells, campaign, {**env, "YS_BIN": str(program), **more})
            launches = [json.loads(line) for line in calls.read_text().splitlines() if '"run"' in line]
            return done, launches, records

        done, launches, records = run("2026-12-01-compare-a-mac")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([launch[launch.index("--runs") + 1] for launch in launches], ["1", "4", "4", "4"], done.stdout + done.stderr)
        first, *counted = (Path(launch[launch.index("--output") + 1]) for launch in launches)
        self.assertEqual([path.parent for path in counted], [records] * 3)
        self.assertEqual([path.stem.split("_")[-1] for path in counted], ["start1", "start2", "start3"])
        self.assertNotIn(records, first.parents)
        self.assertFalse(first.parent.exists())
        self.assertIn(f"first load of {CORE_ID}, which compiles the model for this Mac (not counted", done.stdout)
        (self.work / "fail").touch()
        done, launches, records = run("2026-12-01-compare-b-mac")
        self.assertEqual(len(launches), 1)
        self.assertIn(f"FAIL core-ai {CORE_ID} {TEXT} (first load, exit 1)", (records / "FAILURES.txt").read_text())
        # The screen reads these two lines of the runner.
        found = [pattern.match(line)[1] for line in done.stdout.splitlines()
                 for pattern in (compare_screen.FIRST_LOAD, compare_screen.FIRST_LOAD_FAILED) if pattern.match(line)]
        self.assertEqual(found, [CORE_ID, CORE_ID])
        (self.work / "fail").unlink()
        # A weekly row has neither a start number nor a staged home, and loads the model before its runs too (when it need not: test_coreai_first_load.py).
        cells.write_text(cells.read_text().splitlines()[0].removesuffix(" start=1") + "\n")
        _, launches, _ = run("2026-12-01-compare-c-mac", BENCH_MODEL_HOME="")
        self.assertEqual([launch[launch.index("--runs") + 1] for launch in launches], ["1", "4"])

    # ------------------------------------------------------------ the capture and the report
    def record(self, file, task, index, catalog, fail, number):
        runtime = run_mac_matrix.identity_of(file)[0]
        speed = {"litert-lm": 40, "llama.cpp": 20, "executorch-xnnpack": 10, "core-ai": 32}[runtime]
        record = {"schemaVersion": 1, "id": f"{runtime}-{task}-{number}-{index}", "runtime": runtime, "engineVersion": "v1.5.1",
                  "timestamp": f"2026-12-23T{number:02d}:0{index}:00Z", "task": task,
                  "outputSample": "On-device AI answers without a network, so the phone stays useful on a plane or in a tunnel. It also keeps "
                                  "private data where it is, costs nothing per question, and shows its first words sooner.",
                  "model": dict(catalog[file["runtime"]][0]),
                  "device": {"systemName": "macOS", "modelIdentifier": "Mac16,9"},
                  "parameters": {"maxTokens": 256, "temperature": 0, "topP": 1},
                  "conditions": {"promptVersion": "noref-2026-10-19", "busyOthers": []},
                  "metrics": {"promptTokensPerSecond": 10 * speed, "decodeTokensPerSecond": speed, "coldRun": index == 0,
                              "contextTokensConfigured": 2048, "initialThermalState": "nominal",
                              "promptTokenCount": 1024 if task == NATIVE else 1355, "generatedTokenCount": 256}}
        if runtime == "core-ai":  # the program's own catalog entry, whichever bundle lies in the folder
            record["engineVersion"] = "v1.0.0"
            record["model"] = {"id": file["model_id"], "displayName": "x", "hfRepoId": "", "primaryFile": "",
                               "quantization": "INT4 (dynamic)", "onDiskSizeMB": 327}
        if runtime.startswith("executorch"):
            del record["parameters"], record["metrics"]["contextTokensConfigured"]
            record["metrics"]["harnessStamp"] = executorch_mac.STAMP
            record["conditions"]["runIndex"] = index + 1
            record["model"] = {"id": file["model_id"], "sha256": file["sha256"], "file": Path(file["file"]).name,
                               "quantization": compare.bit_label(file["bits"]), "hfRevision": CHECKPOINT}
            record["conditions"].update(sampler="greedy (--temperature 0: argmax)", maxOutputTokens=256, contextTokens=2048,
                                        textCheck={"status": "FAIL" if fail else "PASS", "flags": ["empty"] if fail else []})
        return record

    def write_start(self, directory, file, task, catalog, fail, number, start):
        arm, mid = run_mac_matrix.identity_of(file)
        records = [self.record(file, task, i, catalog, arm in fail, number) for i in range(4)]
        slug = f"{file['runtime']}_{mid}_{task}".translate(str.maketrans("/.", "__"))
        (directory / f"{slug}_start{start}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
        return records

    def capture(self, *extra, fail=(), runtimes=("executorch", "core-ai")):
        """The run with stand-in records -> (exit code, its folder, error)."""
        self.listed(*runtimes)
        env, args = self.queued_capture(*extra)
        directory = self.private_record_dir()
        manifest = json.loads((directory / "compare.json").read_text())
        catalog = json.loads(Path(env["BENCH_EXTRA_CATALOG"]).read_text())
        everything, failed = [], set()

        def executor(*unused):
            files = {(f["runtime"], f["model_id"]): f for f in manifest["files"]}
            for number, line in enumerate(Path(args[0]).read_text().splitlines()):
                _, runtime, mid, task, *options = line.split()
                if "anchor=1" in options:
                    continue
                start = dict(word.split("=", 1) for word in options)["start"]
                records = self.write_start(directory, files[runtime, mid], task, catalog, fail, number, start)
                failed.update(r["id"] for r in records if r["runtime"] in fail)
                everything.extend(records)
            _, runtime, mid, task, *_ = fixtures.model_list.MAC_ANCHOR.split()
            (directory / "reference.jsonl").write_text("".join(json.dumps(
                {"id": f"reference-{i}", "runtime": runtime, "task": task, "model": {"id": mid}, "timestamp": f"2026-12-23T00:00:0{i}Z",
                 "metrics": {"promptTokensPerSecond": 900, "decodeTokensPerSecond": 90, "coldRun": i == 0}}) + "\n" for i in range(3)))
            return 0

        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                patch.object(run_mac_matrix, "screen_campaign", side_effect=lambda folder: self.write_screen(
                    folder, [r for r in everything if not r["runtime"].startswith("executorch")], failed)), \
                contextlib.redirect_stderr(io.StringIO()) as error, contextlib.redirect_stdout(io.StringIO()):
            rc = run_mac_matrix.main(args)
        return rc, directory, error.getvalue()

    def test_report_has_a_row_a_ratio_and_a_note_for_each(self):
        rc, directory, error = self.capture()
        self.assertEqual(rc, 0, error)
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual(rc, 0, error)
        text, native = output.split("\ntest/toy w8 | ")[1:]
        self.assertIn(f"| {TEXT} | ctx=2048 |", text)
        self.assertEqual(re.findall(r"^\| (\S+) \| [\d.]+ \|", text, re.M),
                         ["litert-lm", "llama.cpp", "core-ai", "executorch-xnnpack"])
        self.assertIn(f"| executorch-xnnpack | 100.00 | 10.00 | 3 | 0.00 | 0 fail / 12 checked | "
                      f"mlboydaisuke/Qwen3-toy-ExecuTorch-w8/{STEM}.pte | body 8, ", text)
        self.assertRegex(text, r"LiteRT-LM / executorch-xnnpack \(.*\): prefill 4\.00x, decode 4\.00x")
        self.assertRegex(text, r"LiteRT-LM / core-ai \(.*\): prefill 1\.25x, decode 1\.25x")
        self.assertEqual(re.findall(r"^\| (\S+) \| [\d.]+ \|", native, re.M), ["litert-lm", "llama.cpp"])
        self.assertIn("executorch-xnnpack: ExecuTorch v1.5.1 on the CPU (XNNPACK, its runner chooses the number of threads); "
                      "the other runtimes use the GPU. It runs the text task only.", output)
        self.assertIn("core-ai: Core AI v1.0.0 on the GPU. It runs the text task only. Its first load compiles the model for "
                      "this Mac and is in no number.", output)

    def test_executorch_note_names_the_processes_that_ran(self):
        for stamp, words in ((executorch_mac.STAMP, "Each start uses four processes, one per run. In runs 2 to 4, each process "
                                                   "writes an extra answer before timing the next one."),
                             (executorch_mac.PASSES_STAMP, "The four runs of a start share one process.")):
            record = {"metrics": {"harnessStamp": stamp}, "engineVersion": "v1.5.1"}
            with contextlib.redirect_stdout(io.StringIO()) as out:
                compare_extra.print_notes("mac", [({"runtime": "executorch-mlx"}, record)])
            self.assertIn("ExecuTorch v1.5.1 on the GPU (MLX delegate)", out.getvalue())
            self.assertTrue(out.getvalue().strip().endswith(words))

    def test_executorch_note_names_the_process_and_thread_count(self):
        record = {"metrics": {"harnessStamp": executorch_mac.PASSES_STAMP + "+threads-8"},
                  "conditions": {"cpuThreads": 8}, "engineVersion": "v1.5.1"}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            compare_extra.print_notes("mac", [({"runtime": "executorch-xnnpack"}, record)])
        self.assertIn("XNNPACK, 8 threads", out.getvalue())
        self.assertIn("The four runs of a start share one process.", out.getvalue())

    def test_executorch_uses_the_median_of_the_three_starts(self):
        rc, directory, error = self.capture()
        self.assertEqual(rc, 0, error)
        paths = sorted(directory.glob("executorch_*.jsonl"))
        self.assertEqual(len(paths), 3)
        for path, median in zip(paths, (10.1, 10.2, 10.3)):
            records = [json.loads(line) for line in path.read_text().splitlines()]
            # Pooling the nine warm runs would give 10.1. The first run of each start never counts.
            for record, speed in zip(records, (1, 10, median, median)):
                record["metrics"].update(decodeTokensPerSecond=speed, promptTokensPerSecond=10 * speed)
            path.write_text("".join(json.dumps(r) + "\n" for r in records))
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual(rc, 0, error)
        self.assertIn("| executorch-xnnpack | 102.00 | 10.20 | 3 |", output)
        paths[1].unlink()
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual(rc, 2, error)
        self.assertIn("ExecuTorch on the long text, start 2 is missing or incomplete.", output)
        self.assertIn("no order: a start did not count", output)

    def test_quick_keeps_the_extra_speeds_without_an_order(self):
        rc, output, error, _ = self.measured("--quick")
        self.assertEqual((rc, error), (0, ""))
        self.assertIn("Each file starts once per task.", output)
        self.assertIn("| executorch-xnnpack | 100.00 | 10.00 | 1 | 0.00 | 0 fail / 4 checked |", output)
        self.assertIn("| core-ai | 320.00 | 32.00 | 1 | 0.00 | 0 fail / 4 checked |", output)
        self.assertRegex(output, r"LiteRT-LM / executorch-xnnpack .*decode 4\.00x.*\n  no order: too few starts")
        self.assertRegex(output, r"LiteRT-LM / core-ai .*decode 1\.25x.*\n  no order: too few starts")
        self.assertNotRegex(output, r"(?:ExecuTorch|Core AI|LiteRT-LM|llama\.cpp) is faster|times as fast as")

    def test_an_older_folder_counts_runs_without_asking_for_more_starts(self):
        rc, directory, error = self.capture("--quick")
        self.assertEqual(rc, 0, error)
        path = directory / "compare.json"
        manifest = json.loads(path.read_text())
        del manifest["starts"]
        path.write_text(json.dumps(manifest))
        for source in directory.glob("*_start1.jsonl"):
            source.rename(source.with_name(source.name.replace("_start1", "")))
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual((rc, error), (0, ""), output)
        self.assertIn("| executorch-xnnpack | 100.00 | 10.00 | 3 | 0.00 | 0 fail / 4 checked |", output)
        self.assertIn("| core-ai | 320.00 | 32.00 | 3 | 0.00 | 0 fail / 4 checked |", output)
        self.assertIn("no order: too few starts", output)
        self.assertNotIn("is faster", output)

    def test_report_of_own_files(self):
        """Who is faster hangs on the bits, the size and the name of a file, and no list has those of a file named with --file. The Mac's
        records do not have its sha256 either."""
        rc, directory, error = self.capture(runtimes=("core-ai",))
        self.assertEqual(rc, 0, error)
        path = directory / "compare.json"
        manifest = json.loads(path.read_text())
        for file in manifest["files"]:
            file["local"] = file["ref"]
        path.write_text(json.dumps(manifest))
        with patch.dict(render_leaderboard.READ_HERE, clear=True):
            rc, output, error = self.cli("--report", str(directory))
            self.assertEqual(rc, 0, error)
            self.assertIn("(same bits)", output)
            self.assertEqual({entry["read_from"] for entry in render_leaderboard.READ_HERE.values()},
                             {f"{manifest['base']}/{file['ref'].removeprefix(f'{Path.home()}/')}" for file in manifest["files"]})

    def test_the_names_of_an_own_file_tell_a_mixture_of_experts(self):
        """A step of one reads few of its weights, so with weights of two widths nobody knows what a step reads. The name of the model,
        of the file or of a folder says that it is one. The home folder of the reader says nothing."""
        width = {"weights": 100, "bpw": 8.5, "widths": {"8": 0.9, "4": 0.1}}
        bits = {"format": "gguf", "bpw": 8.5, "tied_head": True, "groups": {"body": width, "embedding": width}}
        cache = "/home/moe/.cache/huggingface/hub/models--myteam--Big-30B-A3B-8bit/snapshots/0123456789abcdef"
        for base, ref, step in (("myteam/MyModel", "/home/moe/models/mine.gguf", 8.5), ("myteam/MyModel", "/home/moe/Big-30B-A3B/mine.gguf", None),
                                ("myteam/MyModel", cache, None), ("myteam/MyModel", "/home/moe/big_30b_a3b_mixed.gguf", None),
                                ("myteam/MyModel", "/home/moe/Big-30B-A3B-Q8_0.gguf", None), ("myteam/MyMoE", "/home/moe/mine.gguf", None),
                                ("myteam/MyModel", "/home/moe-models/mine.gguf", None)):
            with self.subTest(base=base, ref=ref), patch.dict(render_leaderboard.READ_HERE, clear=True), \
                    patch.object(Path, "home", return_value=Path("/home/moe")):
                files = [{"runtime": "llama.cpp", "model_id": "local/x", "sha256": "a" * 64, "local": ref, "ref": ref, "bits": bits}]
                self.assertEqual(list(compare.comparison_rows(self.work, {"set": "w8", "base": base, "files": files}, {})), [])
                self.assertEqual(render_leaderboard._step_bits(render_leaderboard.READ_HERE["a" * 64]), step)

    def test_the_config_of_an_own_model_tells_a_mixture_of_experts(self):
        """Its own config.json in this computer's Hub cache, or in the model's folder, goes before its name."""
        width = {"weights": 100, "bpw": 8.5, "widths": {"8": 0.9, "4": 0.1}}
        bits = {"format": "gguf", "bpw": 8.5, "tied_head": True, "groups": {"body": width, "embedding": width}}
        for name, experts in (("Plain", 64), ("Named-30B-A3B", 0)):
            snapshot = self.work / f"hub/models--myteam--{name}/snapshots/{'a' * 40}"
            folder = self.work / f"own/{name}"
            for place in (snapshot, folder):
                place.mkdir(parents=True)
                (place / "config.json").write_text(json.dumps({"text_config": {"num_experts": experts}}))
            for base, ref in ((f"myteam/{name}", str(self.work / "mine.gguf")), ("myteam/Unknown", str(folder)), ("myteam/Unknown", f"myteam/{name}/mine.gguf")):
                with self.subTest(base=base, ref=ref), patch.dict(render_leaderboard.READ_HERE, clear=True), patch.dict(os.environ, {"HF_HUB_CACHE": str(self.work / "hub")}):
                    files = [{"runtime": "llama.cpp", "model_id": "local/x", "sha256": "a" * 64, "ref": ref, "bits": bits}]
                    list(compare.comparison_rows(self.work, {"set": "w8", "base": base, "files": files}, {}))
                    self.assertEqual(render_leaderboard._step_bits(render_leaderboard.READ_HERE["a" * 64]), None if experts else 8.5)
                    row = {"model_id": "local/x", "model_file": "mine.gguf", "model_sha256": "a" * 64}
                    self.assertEqual(render_leaderboard._has_experts(row), bool(experts))

    def test_report_with_core_ai_alone_says_that_it_ran_on_the_gpu(self):
        rc, directory, error = self.capture(runtimes=("core-ai",))
        self.assertEqual(rc, 0, error)
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual(rc, 0, error)
        self.assertNotIn("ExecuTorch", output)
        self.assertEqual(re.findall(r"^core-ai: .*(?:GPU|CPU).*$", output, re.M), [
            "core-ai: Core AI v1.0.0 on the GPU. It runs the text task only. Its first load compiles the model for this Mac "
            "and is in no number."])

    # ------------------------------------------------------------ the screen
    mac_record = fixtures.CompareTest.mac_record
    INTERNAL = fixtures.CompareTest.INTERNAL
    assert_plain = fixtures.CompareTest.assert_plain

    def measured(self, *args, fail=(), lost=(), broken=(), runtimes=("executorch", "core-ai")):
        """compare.py in the foreground, as test_compare.py's own `measured`: a stand-in runner prints the lines of
        bench_matrix_mac.sh and writes records. fail: arms whose every reply fails. lost: runtimes that give no record.
        broken: runtimes whose program ends with an error after its runs -> rc, output, error, the log's text."""
        self.no_local_tools()
        self.listed(*runtimes)
        pins = self.work / "engine-pins.json"
        pins.write_text(json.dumps({"core-ai": {"version": "v1.0.0"}}))
        logs = []

        def step(screen, name, command, _cwd):
            logs.append(screen.log_path)
            if name == "dry run":
                return 0
            directory = screen.log_path.parent
            manifest = json.loads((directory / "compare.json").read_text())
            catalog_file = self.private_campaign() / "catalog.json"
            catalog = json.loads(catalog_file.read_text())
            files = {(file["runtime"], file["model_id"]): file for file in run_mac_matrix.capture_files(manifest)}
            hashes, texts, failed, failures = {}, [], set(), []

            def say(text):
                for line in ("\n", f"=== {text} ===\n"):  # as a pipe gives them
                    screen.write(line.encode())

            rows = [line.split() for line in screen.detail.getvalue().splitlines() if line.startswith("mac ")]
            for number, (_, runtime, mid, task, *options) in enumerate(rows):
                if number:
                    say("cooldown 30s")
                start = int(dict(word.split("=", 1) for word in options).get("start", "1"))
                if runtime in lost and start > 1:
                    continue
                if runtime == "core-ai" and start == 1:
                    say(f"first load of {mid}, which compiles the model for this Mac (not counted, 10:00:00)")
                    if runtime in lost:
                        screen.write(b"error: the bundle cannot be read\n")
                        failures.append(f"FAIL {runtime} {mid} {task} (first load, exit 1)")
                        say(f"first load of {mid} failed (exit 1)")
                        continue
                    say("cooldown 30s")
                say(f"CELL {runtime} / {mid} / {task} ctx=2048 runs=4 round={start} (10:00:00)")
                file = files[runtime, mid]
                if runtime in broken and start == 2:
                    failures.append(f"FAIL {runtime} {mid} {task} backend=xnnpack round={start}")
                if "anchor=1" in options:
                    records = [self.mac_record(runtime, {"id": mid, "hfRepoId": file["repo"]}, task, i, 100 + i, file["revision"])
                               for i in range(3)]
                    (directory / "reference.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
                else:
                    records = self.write_start(directory, file, task, catalog, fail, number, start)
                hashes.update({record["id"]: file["sha256"] for record in records})
                if run_mac_matrix.identity_of(file)[0] in fail:
                    failed.update(record["id"] for record in records)
                if task == TEXT and runtime != "executorch":
                    texts += records
                if runtime == "core-ai":
                    with patch.dict(os.environ, {"BENCH_EXTRA_CATALOG": str(catalog_file)}):
                        run_mac_matrix.name_core_ai_file(directory, file)
            say(f"campaign dir: {directory}")
            if failures:
                (directory / "FAILURES.txt").write_text("\n".join(failures) + "\n")
            self.write_screen(directory, texts, failed)
            (directory / "artifact_hashes.json").write_text(json.dumps(hashes))
            return 2 if fail or lost else 0

        with patch.object(compare.sys, "platform", "darwin"), patch.object(compare_screen.Screen, "step", step), \
                patch.object(compare_screen, "this_mac", return_value="Apple M4 Max, 128 GB, macOS 27.0"), \
                patch.object(executorch_mac, "witness", return_value="v1.5.1"), \
                patch.dict(os.environ, {"BENCH_ENGINE_PINS_FILE": str(pins)}):
            rc, output, error = self.cli("test/toy", *args)
        return rc, output, error, logs[0].read_text() if logs else ""

    def test_screen_of_a_run_with_both(self):
        rc, output, error, log = self.measured()
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        start, _, end = output.partition("1 of 19  ")
        self.assertIn(f"  ExecuTorch v1.5.1, on the CPU: {STEM}.pte from mlboydaisuke/Qwen3-toy-ExecuTorch-w8, ", start)
        self.assertIn("  Core AI v1.0.0: bundle from mlboydaisuke/Qwen3-toy-CoreAI-w8, ", start)
        self.assertNotIn("ExecuTorch is left out", start)
        self.assertIn("Each file starts 3 times per task, in turns.\nEach start has 4 runs. Only runs 2 to 4 count toward the speed.", start)
        self.assertIn("Core AI loads its model once before its first measurement. macOS compiles a model at its first load, which can "
                      "take minutes. That time does not count.\n", start)
        self.assertRegex(start, r"this takes about \d+ minutes, without that first load\. Allow up to \d+ minutes on a slower Mac\.\n")
        self.assertRegex(end, r"4 of 19  ExecuTorch reads a long text and writes an answer\n"
                              r"        Reads 100 and writes 10 tokens per second\. About \d+ minutes? left, without Core AI's "
                              r"first load\.\n"
                              r"5 of 19  Core AI loads its model once\. At the first load macOS compiles it, which can take "
                              r"minutes and does not count\.\n        Loaded after \d+ seconds\.\n"
                              r"        Core AI reads a long text and writes an answer\n"
                              r"        Reads 320 and writes 32 tokens per second\. About \d+ minutes? left\.\n6 of 19  ")
        self.assertEqual(re.findall(r"^(\d+) of 19  ", output, re.M), [str(n) for n in range(1, 20)])
        self.assertEqual(re.findall(r"^\d+ of 19  (.+?) (?:reads|loads) ", output, re.M),
                         ["LiteRT-LM", "llama.cpp", "ExecuTorch", "Core AI", "Core AI", "ExecuTorch", "llama.cpp", "LiteRT-LM",
                          "LiteRT-LM", "llama.cpp", "ExecuTorch", "Core AI"])
        self.assertEqual(end.count("Reads 100 and writes 10 tokens per second."), 3)
        self.assertEqual(end.count("Reads 320 and writes 32 tokens per second."), 3)
        self.assertEqual(end.count("Core AI loads its model once."), 1)
        self.assertNotIn("without Core AI's first load", end.split("Loaded after", 1)[1])
        self.assertIn("All checks passed: every run finished, every answer passed the text check", end)
        # The toy files are not in the list of read bits, so the report calls no runtime faster (render_leaderboard.py).
        self.assertIn("\nNot every two of the speeds below can be compared: under each ratio stands which is faster, or why "
                      "neither is called so. ExecuTorch ran on the CPU and the others on the GPU.\n", end)
        self.assertIn("core-ai: Core AI v1.0.0 on the GPU.", end)
        self.assertIn("executorch-xnnpack: ExecuTorch v1.5.1 on the CPU", end)
        self.assertIn("Run: env ", log)

    def test_screen_without_a_cpu_row_compares_all(self):
        rc, output, error, _ = self.measured(runtimes=("core-ai",))
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        self.assertIn("neither is called so.\n", output)
        self.assertNotIn("ExecuTorch", output)

    def test_screen_judges_the_runtimes_on_one_part_of_the_mac_only(self):
        """A CPU speed beside GPU speeds is never called faster. That does not take back what holds between the others."""
        def not_ranked(plat, task, one, other, *_):
            return [] if render_leaderboard.place(plat, one[0]) == render_leaderboard.place(plat, other[0]) else ["another place"]

        with patch.object(render_leaderboard, "not_ranked", side_effect=not_ranked):
            rc, output, error, _ = self.measured()
        self.assertEqual((rc, error), (0, ""))
        self.assertIn("\nThe speeds of LiteRT-LM, llama.cpp and Core AI below can be compared with each other. ExecuTorch ran on "
                      "the CPU and the others on the GPU, so its speed does not show which engine is faster.\n", output)
        self.assertNotIn("Not every two", output)

    def test_screen_of_two_runtimes_on_two_parts_of_the_mac(self):
        rows = [compare_screen.Measurement(f"mac litert-lm a {TEXT} runs=4"),
                compare_screen.Measurement(f"mac executorch b {TEXT} runs=4 backend=xnnpack")]
        self.assertEqual(compare_screen.comparable(rows), "ExecuTorch ran on the CPU and LiteRT-LM on the GPU, so the speeds "
                                                          "below do not show which engine is faster.")
        rows[1] = compare_screen.Measurement(f"mac executorch b {TEXT} runs=4 backend=mlx")
        self.assertEqual(compare_screen.comparable(rows), "Within one table, the speeds can be compared with each other.")
        self.assertRegex(compare_screen.comparable(rows, alike=False), "^Not every two .* or why neither is called so.$")

    def test_screen_when_every_executorch_reply_fails(self):
        rc, output, error, _ = self.measured(fail={"executorch-xnnpack"})
        self.assertEqual((rc, error), (2, ""))
        self.assert_plain(output)
        self.assertNotIn("All checks passed", output)
        self.assertIn("Not every two of the speeds below can be compared", output)
        self.assertIn("gave a broken reply on the long text. Its speed there is not a result.", output)
        self.assertIn("| executorch-xnnpack | — | — | 0 | — | 12 fail / 12 checked", output)
        self.assertIn("reply: the higher number is litert-lm's", output)

    def test_screen_when_the_executorch_program_ends_with_an_error(self):
        rc, output, error, _ = self.measured(broken={"executorch"})
        self.assertEqual((rc, error), (2, ""))
        self.assertIn("| executorch-xnnpack | 100.00 | 10.00 | 3 | 0.00 | 0 fail / 12 checked |", output)
        self.assertIn("no order: a start did not count", output)
        last = output.splitlines()[-1]
        self.assertIn(f"Failed start: executorch {ET_ID} {TEXT} backend=xnnpack round=2.", last)
        self.assertIn("The program of ExecuTorch on the long text ended with an error in one of its starts", last)

    def test_screen_when_core_ai_cannot_load_its_model(self):
        rc, output, error, _ = self.measured(lost={"core-ai"})
        self.assertEqual((rc, error), (2, ""))
        self.assert_plain(output)
        self.assertIn("5 of 19  Core AI loads its model once. At the first load macOS compiles it, which can take minutes and does "
                      "not count.\n        No speed: Core AI could not load the model. The program said: the bundle cannot be "
                      "read\n7 of 19  ", output)
        self.assertIn("Not all checks passed.\n  Core AI has no speed below: the measurement did not finish.\n", output)
        self.assertNotIn("Core AI reads", output)
        for start in (1, 2, 3):
            self.assertIn(f"Core AI on the long text, start {start} is missing or incomplete.", output)

    def test_screen_names_what_is_left_out_and_what_is_missing(self):
        self.no_local_tools()
        self.listed("executorch", "core-ai", place=False)
        shutil.rmtree(self.checkpoint)
        self.swift.write_text("")
        rc, output, error = self.cli("test/toy", "--dry-run")
        self.assertEqual((rc, error), (0, ""))
        plain = output.partition("\nThe plan, as the programs read it:\n")[0]
        self.assert_plain(plain)
        self.assertIn("  Core AI is left out: the benchmark program does not know this model at these bits "
                      f"({CORE_ID})\n", plain)
        self.assertNotIn("first load", plain)
        with patch.object(compare.sys, "platform", "darwin"):
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 2)
        self.assertRegex(error, r"^compare: 1 model file.* is not here yet\. Download first: \./bench compare test/toy --set w8 --fetch\n$")
        file, files = self.listed_file("executorch"), self.executorch_files()
        tokenizer = {"tokenizer.json": self.tokenizer, "tokenizer_config.json": b"{}"}
        with self.hub_with({(file["repo"], file["revision"]): files, ("test/toy", CHECKPOINT): tokenizer}):
            rc, output, error = self.cli("test/toy", "--fetch")
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        self.assertRegex(output, rf"\n1 of 1  {STEM}\.pte from \S+, .*, and the tokenizer of its model\n")
        shutil.rmtree(self.checkpoint)
        with patch.object(compare.sys, "platform", "darwin"):
            rc, _, error = self.cli("test/toy")
        self.assertEqual((rc, error), (2, "compare: The tokenizer for ExecuTorch is not here yet. Download first: "
                                          "./bench compare test/toy --set w8 --fetch\n"))
        with self.hub_with({("test/toy", CHECKPOINT): tokenizer}):
            rc, output, error = self.cli("test/toy", "--fetch")
        self.assertEqual((rc, error), (0, ""))
        self.assertIn("\nDownloading the tokenizer for ExecuTorch.\n1 of 1  The tokenizer of test/toy: ExecuTorch reads the text "
                      "with it\n", output)

    def listed_file(self, runtime):
        return next(f for f in json.loads(self.list_file.read_text())["models"][0]["files"] if f["runtime"] == runtime)

    def test_versions_are_the_ones_the_records_will_name(self):
        pins = self.work / "engine-pins.json"
        files = [{"runtime": "executorch", "backend": "xnnpack"}, {"runtime": "core-ai"}, {"runtime": "litert-lm"}]
        self.assertEqual(compare_extra.versions(files, pins), {})  # no pins file, and a runner that no release has
        pins.write_text(json.dumps({"core-ai": {"version": "1.0.0"}}))
        with patch.object(executorch_mac, "witness", return_value="v1.5.1") as witness:
            self.assertEqual(compare_extra.versions(files, pins), {"executorch": "v1.5.1", "core-ai": "1.0.0"})
        witness.assert_called_once_with("llama_main", sha(b"runner"), "xnnpack")

    def test_core_ai_records_name_the_file_that_ran(self):
        rc, directory, error = self.capture()
        self.assertEqual(rc, 0, error)
        paths = sorted(directory.glob("core-ai_*.jsonl"))
        self.assertEqual([p.stem.split("_")[-1] for p in paths], ["start1", "start2", "start3"])
        records = [json.loads(line) for path in paths for line in path.read_text().splitlines()]
        self.assertEqual(len(records), 12)
        for record in records:
            self.assertEqual((record["model"]["id"], record["model"]["hfRepoId"], record["model"]["quantization"]),
                             (CORE_ID, "mlboydaisuke/Qwen3-toy-CoreAI-w8", compare.bit_label(self.bits)))
            self.assertEqual(record["model"]["sha256"], answer_check.content_key(
                self.hub("mlboydaisuke/Qwen3-toy-CoreAI-w8", "e" * 40) / "bundle", "core-ai"))

    def test_core_ai_first_capture_names_the_staged_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / "core-ai_retry.jsonl.attempt1"
            aside = folder / "core-ai_manual.jsonl.attempt1"
            catalog = folder / "catalog.json"
            catalog.write_text(json.dumps({"core-ai": [{"id": CORE_ID, "hfRepoId": "example/model"}]}))
            record = json.dumps({"runtime": "core-ai", "model": {"id": CORE_ID}}) + "\n"
            path.write_text(record)
            aside.write_text(record)
            with patch.dict(os.environ, BENCH_EXTRA_CATALOG=str(catalog)), \
                    patch("build_summary.made_again", side_effect=lambda p: "first" if Path(p) == path else None):
                run_mac_matrix.name_core_ai_file(folder, {"runtime": "core-ai", "model_id": CORE_ID, "sha256": "recorded-artifact"})
            self.assertEqual(json.loads(path.read_text())["model"]["sha256"], "recorded-artifact")
            self.assertEqual(aside.read_text(), record)

    def failed_reply(self, arm, mid):
        rc, directory, error = self.capture(fail={arm})
        self.assertEqual(rc, 2)
        self.assertIn(f"no speed for {arm} {mid} {TEXT}", error)
        rc, output, _ = self.cli("--report", str(directory))
        self.assertEqual(rc, 2)
        self.assertRegex(output, rf"\| {arm} \| — \| — \| 0 \| — \| 12 fail / 12 checked")
        self.assertNotIn(f"LiteRT-LM / {arm}", output)
        self.assertIn("LiteRT-LM / llama.cpp", output)

    def test_a_failed_executorch_reply_gives_no_number_and_no_ratio(self):
        self.failed_reply("executorch-xnnpack", ET_ID)

    def test_a_failed_core_ai_reply_gives_no_number_and_no_ratio(self):
        self.failed_reply("core-ai", CORE_ID)

    def test_an_executorch_record_with_another_sampler_stays_apart(self):
        record = {"runtime": "executorch-xnnpack", "model": {}, "conditions": {"sampler": "top-k", "maxOutputTokens": 256}}
        self.assertIs(compare_extra.same_words(record), record)
        other = {"runtime": "llama.cpp", "conditions": {"sampler": "greedy (--temperature 0: argmax)"}}
        self.assertIs(compare_extra.same_words(other), other)


class ExtraPhoneTest(unittest.TestCase):
    """The phones run the rows model_list writes for them, so a runtime a phone cannot run has none."""
    cli = fixtures.CompareTest.cli
    dry = fixtures.PhoneCompareTest.dry
    check_plan = ExtraCompareTest.check_plan
    write_size_line = fixtures.PhoneCompareTest.write_size_line
    phone_folder = fixtures.PhoneCompareTest.phone_folder
    write = ExtraCompareTest.write
    recipe = ExtraCompareTest.recipe

    def setUp(self):
        fixtures.PhoneCompareTest.setUp(self)
        self.tokenizer = b'{"tokenizer": 1}'
        data, known = json.loads(self.list_file.read_text()), json.loads(self.bits_file.read_text())
        for file in ({"runtime": "executorch", "repo": "mlboydaisuke/Qwen3-toy-ExecuTorch-w8", "file": f"{STEM}.pte",
                      "sha256": sha(b"pte"), "backend": "xnnpack", "recipe": "et1.5.1-xnnpack-dyn8-emb8"},
                     {"runtime": "core-ai", "repo": "mlboydaisuke/Qwen3-toy-CoreAI-w8", "file": "bundle", "sha256": "f" * 64}):
            file.update(revision="e" * 40, bytes=1000, shards=1, answers={"cpu": {"result": "pass"}}, set="w8")
            data["models"][0]["files"].append(file)
            data["models"][0]["sets"]["w8"][file["runtime"]] = [model_list.ref_of(file)]
            known[file["sha256"]] = {**self.bits, "format": model_files.FORMATS[file["runtime"]]}
        self.list_file.write_text(json.dumps(data))
        self.bits_file.write_text(json.dumps(known))
        with patch.object(model_list, "week", lambda platform, d: {"jobs": []}):  # as the fixtures' own catalog
            self.catalog.write_text(model_list.catalog({**data, "models": data["models"][:1]}, known))

    def arms(self, output, platform):
        return {line.split()[1] for line in output.splitlines() if line.startswith(platform + " ") and "anchor=1" not in line}

    def test_an_android_phone_has_no_core_ai_and_runs_executorch_when_its_inputs_are_here(self):
        rc, output, error = self.dry("s26", "--verbose")
        self.assertEqual(rc, 0, error)
        self.assertEqual(self.arms(output, "android"), {"litert-lm", "llama.cpp"})
        self.assertNotIn("core-ai", output)
        self.assertRegex(output, rf"held on s26: \S+{STEM}\.pte is not staged \(ET_MODEL_DIR=")
        folder = self.work / "et"
        self.write(folder, {f"{STEM}.pte": b"pte", f"{STEM}.recipe.json": json.dumps(self.recipe()).encode(),
                            "tokenizer.json": self.tokenizer})
        write_prompt({"tokenizer_directory": CHECKPOINT}, folder / f"{STEM}.prompts")
        self.write(self.repo, {f"prompts/text/{TEXT}.txt": (REPO / f"prompts/text/{TEXT}.txt").read_bytes()})
        recipes = self.work / "recipes.json"
        recipes.write_text(json.dumps({"et1.5.1-xnnpack-dyn8-emb8": {"runner": "llama_main", "executorch": "1.5.1", "label": "w8"}}))
        env = patch.dict(os.environ, {"ET_MODEL_DIR": str(folder), "BENCH_EXTRA_RECIPES": str(recipes)})
        env.start()
        self.addCleanup(env.stop)
        rc, output, error = self.dry("s26", "--verbose")
        self.assertEqual(rc, 0, error)
        self.assertEqual(self.arms(output, "android"), {"litert-lm", "llama.cpp", "executorch"})
        self.assertNotIn("held on", output)
        return folder

    def test_an_android_phone_does_not_run_another_file_under_the_listed_name(self):
        folder = self.test_an_android_phone_has_no_core_ai_and_runs_executorch_when_its_inputs_are_here()
        self.write(folder, {f"{STEM}.pte": b"own", f"{STEM}.recipe.json": json.dumps(self.recipe(b"own")).encode()})
        rc, output, error = self.dry("s26", "--verbose")
        self.assertEqual(rc, 0, error)
        self.assertEqual(self.arms(output, "android"), {"litert-lm", "llama.cpp"})
        self.assertIn(f"held on s26: {folder}/{STEM}.pte is another file than mlboydaisuke/Qwen3-toy-ExecuTorch-w8/{STEM}.pte: "
                      f"its sha256 is {sha(b'own')}: ", output)

    def test_a_phone_report_counts_only_records_that_name_the_listed_file(self):
        self.test_an_android_phone_has_no_core_ai_and_runs_executorch_when_its_inputs_are_here()
        folder = self.phone_folder("s26", "android")
        manifest = json.loads((folder / "compare.json").read_text())
        records = folder / "app-path-android"
        records.mkdir()
        (folder / "SESSION.json").write_text(json.dumps({"admitted": True, "reason": "x"}))
        for pte, code in ((b"pte", 0), (b"own", 2)):
            for runtime, model_id, task in manifest["requested_cells"]:
                for run in range(3):
                    model = {"id": model_id, **({"sha256": sha(pte)} if runtime.startswith("executorch") else {})}
                    (records / f"{runtime}-{run}.json").write_text(json.dumps({
                        "id": f"{runtime}-{run}", "runtime": runtime, "engineVersion": "v1", "task": task, "model": model,
                        "device": {"systemName": "Android", "modelIdentifier": "Example"},
                        "conditions": {"textCheck": {"status": "PASS", "flags": []}},
                        "metrics": {"decodeTokensPerSecond": 20, "promptTokensPerSecond": 200, "coldRun": True}}))
            rc, output, error = self.cli("--report", str(folder))
            self.assertEqual(rc, code, error)
            row = re.search(r"^\| executorch-xnnpack \|.*$", output, re.M)[0]
            self.assertEqual("| 20.00 |" in row, code == 0, row)
            self.assertEqual("/ executorch-xnnpack: " in output, code == 0)
            self.assertEqual("Not counted: executorch-xnnpack " in output, code == 2)
        self.assertIn("incomplete comparison cells: executorch-xnnpack ", error)

    def test_a_core_ai_record_of_a_phone_never_stands_for_a_listed_file(self):
        """The app's records do not say which bundle ran, and the weekly one has the same id."""
        files = [{"runtime": "core-ai", "sha256": "f" * 64}, {"runtime": "litert-lm", "sha256": "a" * 64}]
        self.assertFalse(compare_extra.names_listed_file({"runtime": "core-ai", "model": {"quantization": "INT4"}}, files))
        self.assertTrue(compare_extra.names_listed_file({"runtime": "litert-lm-gpu", "model": {}}, files))

    def test_an_iphone_has_no_executorch_and_holds_core_ai(self):
        rc, output, error = self.dry("iphone18pro", "--verbose")
        self.assertEqual(rc, 0, error)
        self.check_plan(output, standard=("litert-lm", "llama.cpp", "mlx-swift"), platform="ios")
        self.assertNotIn("executorch", output)
        self.assertIn("held on iphone18pro: nothing reads which Core AI bundle lies on the phone, so it may be another one than "
                      f"mlboydaisuke/Qwen3-toy-CoreAI-w8/bundle: ios core-ai {CORE_ID} ", output)


if __name__ == "__main__":
    unittest.main()
