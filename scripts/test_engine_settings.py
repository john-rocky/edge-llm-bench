"""Offline checks for what a counted call can pass to an engine."""
import ast
import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import build_summary
from engine_settings import reported, settings
import same_way
import parsers
import run_cell

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "methodology/engine-settings.tsv"
PRINTS = Path(__file__).with_name("engine_settings.sha256")
with TABLE.open(encoding="utf-8") as file:
    reader = csv.DictReader(file, delimiter="\t")
    COLUMNS = reader.fieldnames
    ROWS = list(reader)


def sites():
    found = {}
    for number, row in enumerate(ROWS, 2):
        for site in row["code"].split(","):
            found.setdefault(site, []).append(str(number))
    return found


def function(site):
    name, symbol = site.split(":")
    source = (ROOT / name).read_text(encoding="utf-8")
    if name.endswith(".py"):
        assert re.search(r"^ *def " + symbol + r"\(", source, re.M), site
        return None
    if name.endswith(".sh"):
        start = symbol + r"\(\)\s*\{"
    elif symbol == "init":
        start = r"init\("
    else:
        start = r"(?:[\w()]+[ \t]+)*(?:func|var|fun)[ \t]+" + symbol + r"\b"
    match = re.search(r"^([ \t]*)" + start, source, re.M)
    assert match, site
    lines = source[match.start():].splitlines()
    for i, line in enumerate(lines):
        # A shell parameter expansion can also end at the start of a line.
        if (line == match[1] + "}" if name.endswith(".sh") else line.startswith(match[1] + "}")) or (i == 0 and "{" in line and line.endswith("}")):
            return "\n".join(lines[:i + 1])
    raise ValueError(f"Cannot find end of {site}")


def fingerprints():
    for site in sorted(sites()):
        try:
            code = function(site)
        except (AssertionError, OSError, ValueError) as error:
            raise AssertionError(f"Review methodology/engine-settings.tsv lines {', '.join(sites()[site])} "
                                 f"for {site}, then run python3 -B scripts/test_engine_settings.py --renew") from error
        if code:
            yield site, hashlib.sha256(code.encode()).hexdigest()


# Recognise the SDK calls even in a new tool. The few inputs that are passed by
# keyword are data or printing controls. All other keywords must come from settings().
SDK = set("""Engine Benchmark CPU GPU SamplerConfig ThinkingConfig SpeculativeDecodingConfig
             create_conversation send_message send_message_stream set_search_options
             apply_chat_template stream_generate generate Qwen3TtsPipeline synthesize
             from_pretrained""".split())
BINARY = re.compile(r"(?:llama-(?:bench|server|cli)|litert_lm_(?:advanced|endurance)_main|ortgenai_run|llama_main|gemma4_main)\b")
LAUNCH = {"llama_runs", "llama_server", "engine_command", "runner_command", "ask_llama",
          "lab_args", "server_args", "server_request", "llama_request", "llama_server_request", "short_question"}


def called(node):
    return getattr(node, "attr", getattr(node, "id", ""))


def problems(path, source):
    tree = ast.parse(source, path)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

    def scope(node):
        while node in parents and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            node = parents[node]
        return getattr(node, "name", "")

    origins = {(scope(n), called(t)) for n in ast.walk(tree) if isinstance(n, ast.Assign)
               and isinstance(n.value, ast.Call) and called(n.value.func) == "settings" for t in n.targets}
    # A worker may pass the plan it has just built into its inner loop.
    for file, method, name in (("litertlm_package_bench.py", "replies", "plan"),
                               ("litertlm_package_bench.py", "benchmark", "plan"),
                               ("litertlm_package_windows.py", "one_message", "turn"),
                               ("mlxlm_mac.py", "generate", "plan"),
                               ("answer_check.py", "vlm_replies", "plan"),
                               ("answer_check.py", "mlx_lm_replies", "plan")):
        if path.name == file:
            origins.add((method, name))

    def planned(node):
        if not isinstance(node, ast.Attribute):
            return False
        obj = node.value
        return ((scope(node), called(obj)) in origins or
                isinstance(obj, ast.Call) and called(obj.func) == "settings")

    # Track local aliases so copying out an argv or a JSON body cannot hide a later edit.
    aliases = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            for target in n.targets:
                if isinstance(target, ast.Name):
                    aliases.setdefault((scope(n), target.id), []).append(n)

    def argument(node):
        if isinstance(node, ast.Name):
            assignments = aliases.get((scope(node), node.id), [])
            previous = max((a for a in assignments if a.lineno < node.lineno), key=lambda a: a.lineno, default=None)
            if previous:
                node = previous.value
        return planned(node) and node.attr != "record"

    for node in ast.walk(tree):
        where = f"{path}:{getattr(node, 'lineno', 1)}"
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.BitOr)) and argument(node.left):
            yield f"{where} extends an engine argument"
        if isinstance(node, ast.Call) and (called(node.func) in SDK or
                                           called(node.func) == "load" and isinstance(node.func, ast.Name) and "mlx_lm" in source):
            for kw in node.keywords:
                if kw.arg is None and (planned(kw.value) or (scope(node) == "run_bf16" and called(kw.value) == "ids")):
                    continue
                if called(node.func) == "generate" and kw.arg in ("prompt", "verbose"):
                    continue
                if called(node.func) == "stream_generate" and kw.arg == "prompt_progress_callback":
                    continue  # it is told how far the prompt is and sets nothing
                yield f"{where} {called(node.func)} takes {ast.unparse(kw)} outside settings()"
        if isinstance(node, ast.Call) and called(node.func).startswith("with_") and "import uzu" in source:
            if called(node.func) != "with_text":
                yield f"{where} SDK option outside settings()"
        if isinstance(node, (ast.List, ast.Tuple, ast.JoinedStr, ast.Constant)):
            parts = getattr(node, "elts", getattr(node, "values", [node]))
            strings = [n.value for n in parts if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            words = " ".join(strings)
            if isinstance(parents.get(node), ast.keyword) and parents[node].arg == "help":
                continue
            command = re.match(r"^(?:\S*/)?" + BINARY.pattern + r"(?:\.exe)?\s+-", words)
            if scope(node) in LAUNCH or command:
                # The Linux comparison also starts the Python worker and taskset.
                if scope(node) == "engine_command" and path.name == "run_linux_cpu.py":
                    if words in {"--model", "--threads", "--context", "-c", "--model --threads --context", "taskset -c"}:
                        continue
                if words != "--version" and re.search(r"(?:^|\s)--?[a-zA-Z]", words) and "\n" not in words:
                    yield f"{where} engine command outside settings()"
        if isinstance(node, ast.Dict) and "messages" in {getattr(key, "value", None) for key in node.keys}:
            if scope(node) in LAUNCH or "chat/completions" in source:
                yield f"{where} builds a request outside settings()"
        if isinstance(node, (ast.Assign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if (isinstance(node, ast.AugAssign) or isinstance(t, ast.Attribute) and not planned(node.value)) and argument(t):
                    yield f"{where} extends an engine argument"
                if isinstance(t, ast.Subscript) and (argument(t.value) or
                        (scope(t) in LAUNCH and called(t.value) in {"payload", "body", "options", "args", "cmd"})):
                    yield f"{where} changes an engine argument"
        if isinstance(node, ast.Call) and called(node.func) in {"update", "append", "extend", "setdefault"}:
            obj = getattr(node.func, "value", None)
            if obj and (argument(obj) or (scope(node) in LAUNCH and called(obj) in {"payload", "body", "options"})):
                yield f"{where} changes an engine argument"


class Rules(unittest.TestCase):
    def test_summary_command_stops(self):
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder) / "invented.jsonl"
            raw.write_text(json.dumps({"id": "test", "conditions": {"engineSettings": {"invented": 1}}}) + "\n")
            result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/build_summary.py"),
                                     "--raw-dir", str(raw), "--out-dir", folder], text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("invented.jsonl", result.stderr)
            self.assertIn("engine-settings.tsv: invented", result.stderr)

    def test_missing_is_unknown(self):
        old = {"conditions": {}}
        build_summary.check_engine_settings(old, "old")
        self.assertFalse(same_way.settings_of(old))
        self.assertEqual(old["conditions"], {})
        self.assertEqual(reported('RUN {"pass": 1}', "RUN "), {})
        for value in (None, [], "default"):
            with self.assertRaises(ValueError):
                build_summary.check_engine_settings({"conditions": {"engineSettings": value}}, "bad")

    def test_invented_tools(self):
        for source in ('lm.Engine(path, magic=1)', 'kwargs = {"magic": 1}\nlm.Benchmark(path, **kwargs)',
                       'subprocess.run(["llama-server", "--magic", "1"])',
                       'plan = settings("request", "text", prompt, 10)\nplan.options["magic"] = 1',
                       'plan = settings("request", "text", prompt, 10)\nbody = plan.options\nbody.update(magic=1)',
                       'plan = settings("server", "linux")\ncmd = plan.args + ["--magic"]',
                       'def server_request():\n    return {"messages": [], "magic": 1}',
                       'def llama_runs():\n    payload.update(magic=1)'):
            self.assertTrue(list(problems(Path("invented.py"), source)), source)

    def test_tools(self):
        errors = []
        tools = [*ROOT.glob("*.py")]
        for folder in ("scripts", "android", "windows", "tools", "apple", "ios", "ops"):
            tools.extend((ROOT / folder).rglob("*.py"))
        for path in tools:
            if path.name.startswith("test_") or "selftest" in path.name or path.name == "engine_settings.py":
                continue
            if path.relative_to(ROOT).as_posix() == "scripts/executorch/make_prompts.py":
                continue  # prepares input files
            text = path.read_text(encoding="utf-8")
            if BINARY.search(text) or any(word + "(" in text for word in SDK | LAUNCH) or "settings(" in text:
                errors.extend(problems(path, text))
        self.assertFalse(errors, "\n" + "\n".join(errors))

    def test_table(self):
        self.assertEqual(COLUMNS, [
            "runtime", "setting", "we_pass", "makers_default", "why", "source",
            "names", "where", "in_the_record_as", "code",
        ])
        keys = set()
        for number, row in enumerate(ROWS, 2):
            with self.subTest(line=number):
                key = row["runtime"], row["setting"], row["where"]
                self.assertNotIn(key, keys)
                keys.add(key)
                self.assertNotIn(None, row)
                self.assertTrue(all(v and v.strip() for k, v in row.items() if k != "where"))
                self.assertIsNotNone(row["where"])
                self.assertRegex(row["why"], r"^(task|maker|trial|same for all|place|open) - \S")
                self.assertLessEqual(len(row["why"].split(" - ", 1)[1].split()), 12)
                self.assertRegex(row["source"], r":\d+|results/trials/")
                names = row["names"].split()
                self.assertEqual(len(names), len(set(names)))
                records = row["in_the_record_as"].split(",")
                self.assertEqual(len(names), len(records))
                for name, paths in zip(names, records):
                    for path in paths.split(" or "):
                        self.assertTrue(path.strip())
                        if path.startswith("conditions.engineSettings."):
                            self.assertEqual(path, "conditions.engineSettings." + name)
        self.assertEqual(build_summary.setting_names(), {n for r in ROWS for n in r["names"].split()})

    def test_literal_options(self):
        # Check literal options even on paths with no published records. Dynamic
        # names also go through check_engine_settings when the summary reads them.
        path = "scripts/engine_settings.py"
        tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
        for func in tree.body:
            if not isinstance(func, ast.FunctionDef):
                continue
            site = f"{path}:{func.name}"
            listed = {name for row in ROWS if site in row["code"].split(",") for name in row["names"].split()}
            for node in ast.walk(func):
                if isinstance(node, ast.Call):
                    method = called(node.func)
                    if method == "flag" and node.args and isinstance(node.args[0], ast.Constant):
                        self.assertIn(node.args[0].value, listed, site)
                    if method in ("keywords", "environment") or (
                            method == "update" and isinstance(node.func, ast.Attribute)
                            and called(node.func.value) in ("record", "r")):
                        for kw in node.keywords:
                            if kw.arg:
                                self.assertIn(kw.arg, listed, site)
                if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
                        and called(node.value) in ("record", "r") and isinstance(node.slice, ast.Constant)):
                    self.assertIn(node.slice.value, listed, site)

    def test_fairness_table(self):
        rules = TABLE.with_name("fairness-rules.md").read_text(encoding="utf-8")
        section = rules.split("#### What we pass to the engine\n", 1)[1].split("\n#", 1)[0]
        lines = [line.strip() for line in section.splitlines() if line.lstrip().startswith("|")]
        self.assertLessEqual(len(lines), 16)
        self.assertEqual(lines[:2], [
            "| Runtime | Setting | What we pass | Maker's default | Why |",
            "|---|---|---|---|---|",
        ])
        # Select by spelling, including both rows when the reasons differ.
        choices = {
            "LiteRT-LM": {"thread_count", "--speculative_decoding", "cache_dir", "--sleep_between_iterations"},
            "llama.cpp": {"taskset", "n_threads", "cache_prompt", "-fa", "n_ubatch"},
            "MLX": {"prefill.stepSize"},
            "ONNX Runtime": {"--rest"},
            "ExecuTorch": {"--cpu_threads"},
        }
        expected = ["| " + " | ".join(row[k] for k in COLUMNS[:5]) + " |" for row in ROWS
                    if choices.get(row["runtime"], set()).intersection(row["names"].split())]
        self.assertEqual(lines[2:], expected)

    def test_mac_mlx_uses_the_leaderboard_table(self):
        import render_leaderboard as board
        with patch.dict(board.MLX_VARIABLE, {"org/other": "+mlx-sdpa-d512-min-kl-4096"}, clear=True):
            with patch.dict("os.environ", {}, clear=True):
                key = "MLX_SDPA_D512_MIN_KL"
                plan = settings("mlx", 256, 2048, model_id="Org/Other-it")
                self.assertEqual((plan.env[key], plan.record[key]), ("4096", "4096"))
                self.assertNotIn(key, settings("mlx", 256, 2048, model_id="org/gemma-4-e2b").env)

    def test_launch_settings_and_clocks(self):
        # The matrix uses the phone server flags. The separate PC comparison disables warm-up.
        matrix = settings("windows-server", SimpleNamespace(parsers=parsers), ["-m", "file"], None)
        self.assertNotIn("--no-warmup", matrix.args)
        for route in ("pc", "linux"):
            self.assertIn("--no-warmup", settings("server", route).args)
        for route in ("pc", "linux", "mac", "check"):       # a server that keeps old prompts takes up to 8 GiB from what runs beside it
            self.assertEqual(settings("server", route, threads=4).record["--cache-ram"], "0")
        timings = dict(prompt_ms=7, prompt_n=12, predicted_n=2, prompt_per_second=1700, predicted_per_second=50)
        answer = json.dumps(dict(timings=timings))
        self.assertEqual(parsers.parse_llama_server(answer)[0]["firstTokenLatencyMS"], timings["prompt_ms"])
        for name in ("fairness-rules.md", "measurement.md"):
            words = TABLE.with_name(name).read_text(encoding="utf-8")
            for key in ("prompt_ms", "--no-warmup", "BENCH_WARM_REST", "23 December 2026", "b11469"):
                self.assertIn(key, words, name)
        task = "native-benchmark-1024x256"
        for phase, count in (("prefill", 1), ("decode", 2)):
            self.assertTrue(run_cell.llama_bench_counts(task, phase).endswith(f"-r {count}"))
        for release, threads in (("b11469", 6), ("b13368", 4)):
            self.assertEqual(run_cell.script_settings(release + "-snapdragon")["threads"], threads)
        self.assertEqual(run_cell.executorch_threads_flag("xnnpack", "Pixel 8a"), " --cpu_threads=4")
        self.assertEqual(run_cell.executorch_threads_flag("xnnpack", "SM-S942Q"), " --cpu_threads=8")
        for rest, place in ((0, "cpu"), (120, "cpu"), (120, "gpu")):
            with patch.object(run_cell, "WARM_REST", rest):
                cmd = settings("android", run_cell, "litert-lm", place, "file", task, None, 256, None, None, regime="warm").command[0]
                self.assertEqual("--sleep_between_iterations=120s" in cmd, rest == 120 and place == "cpu")

    def test_other_languages(self):
        saved = dict(line.split() for line in PRINTS.read_text().splitlines())
        now = dict(fingerprints())
        changed = [f"{site} at methodology/engine-settings.tsv lines {', '.join(lines)}"
                   for site, lines in sites().items() if now.get(site) != saved.get(site)]
        self.assertTrue(saved == now, "\nReview " + "\n".join(changed) +
                         "\nThen run python3 -B scripts/test_engine_settings.py --renew")

    def test_native_prompt_text(self):
        import gen_task_prompts as prompts
        import run_windows_matrix as windows
        import windows_ssh_executor
        lengths = sorted(int(k.split("-")[2]) for k in prompts.PROMPTS
                         if k.startswith("long-context-") and k.endswith("-gen256"))
        swift = (ROOT / "ios/BenchmarkApp/Sources/Runtimes/MediaPipeRuntime.swift").read_text()
        self.assertIn(f"let lengths = {lengths}", swift)
        self.assertIn("prompt: try Self.nativeText(prefillTokens)", swift)
        self.assertIn("nativeMessage = try Self.nativeText(prefillTokens)", swift)
        self.assertIn("conversation.sendMessage(Message(message))", swift)
        for p in (20, 1025, *lengths, 65536):
            target = next((size for size in lengths if size >= p), max(lengths))
            base = (ROOT / f"prompts/text/long-context-{target}-gen256.txt").read_text()
            message = prompts.native_text(p)
            self.assertGreaterEqual(len(message.split()), 2 * p)
            self.assertEqual(message, "\n".join([base] * message.count(base)))
            task = f"native-benchmark-{p}x256"
            self.assertEqual(Path(run_cell.prompt_file(task, "text")).read_text(), message)
            for backend in ("cpu", "gpu", "npu"):
                arguments = ("litert-lm", backend, "/model", task, "/prompt", None, None, None)
                options = {"engine_dir": "/build"} if backend == "npu" else {}
                plain = run_cell.engine_command(*arguments, **options)
                text = run_cell.engine_command(*arguments, native_prompt="text", **options)
                self.assertEqual(text[0], plain[0].replace("--benchmark ", "--input_prompt_file=/prompt --benchmark "))
                self.assertIn(f"--benchmark_prefill_tokens={p} --benchmark_decode_tokens=256", text[0])
                self.assertEqual(text[1:], plain[1:])
        task = "native-benchmark-1024x256"
        with tempfile.TemporaryDirectory() as folder, patch.object(windows_ssh_executor, "root", return_value="job"), \
                patch.object(windows_ssh_executor, "job_for_host", return_value={}):
            row = windows.WinRow(0, "litert-lm", "cpu", "org/m", task, 1, 2048, False, "litert-lm-cpu", native_prompt="text")
            windows_ssh_executor.write_job(SimpleNamespace(rows=[row], job={}), Path(folder))
            self.assertEqual((Path(folder) / "prompts" / f"{task}.txt").read_text(), prompts.native_text(1024))

        lm = SimpleNamespace(interfaces=SimpleNamespace(CPU=dict), Backend=SimpleNamespace(CPU=dict),
                             SpeculativeDecodingMode=SimpleNamespace(OFF="OFF"), SpeculativeDecodingConfig=dict)
        for api in ("shared", "windows", "mac"):
            args = dict(api=api, prefill=1024, decode=256)
            fill = settings("package", lm, "cpu", 2048, **args)
            plan = settings("package", lm, "cpu", 2048, prompt=prompts.native_text(1024), **args)
            self.assertNotIn("prompt", fill.options)
            self.assertEqual(plan.options, {**fill.options, "prompt": prompts.native_text(1024)})
            self.assertEqual(plan.record, {**fill.record, "prompt": "text"})
            build_summary.check_engine_settings({"conditions": {"engineSettings": plan.record}}, "package")

    def test_package(self):
        lm = SimpleNamespace(interfaces=SimpleNamespace(CPU=dict, GPU=dict),
                             SpeculativeDecodingMode=SimpleNamespace(OFF="OFF"), SpeculativeDecodingConfig=dict)
        for backend in ("cpu", "gpu"):
            plan = settings("package", lm, backend, 2048, "cache", 4, prefill=1024, decode=256)
            cpu = backend == "cpu"
            self.assertEqual(plan.options, dict(backend={"thread_count": 4} if cpu else {}, prefill_tokens=1024,
                                                decode_tokens=256, max_num_tokens=2048, cache_dir="cache" if cpu else ":nocache",
                                                speculative_decoding_config={"mode": "OFF"}))
            self.assertEqual(plan.record, {"backend": backend, "prefill_tokens": 1024, "decode_tokens": 256,
                                           "max_num_tokens": 2048, "cache_dir": "directory" if cpu else ":nocache",
                                           "speculative_decoding_config.mode": "OFF", **({"thread_count": 4} if cpu else {})})
            build_summary.check_engine_settings({"conditions": {"engineSettings": plan.record}}, "package")

    def test_windows_package(self):
        lm = SimpleNamespace(interfaces=SimpleNamespace(CPU=dict, GPU=dict))
        for backend in ("cpu", "gpu"):
            for counts in ({}, dict(prefill=1024, decode=256)):
                plan = settings("package", lm, backend, 2048, "job" if backend == "cpu" else None, api="windows", **counts)
                self.assertEqual(plan.options["cache_dir"], "job" if backend == "cpu" else ":nocache")
                self.assertEqual(plan.record["cache_dir"], "directory" if backend == "cpu" else ":nocache")

    def test_launch_order(self):
        parts = [settings("server", "prefix", threads=4, context=2048),
                 settings("server", "prefix", threads=2)]
        self.assertEqual(settings("phases", parts).record,
                         {"-t": ["4", "2"], "-tb": ["4", "2"], "-c": ["2048", None]})

    def test_conversation(self):
        lm = SimpleNamespace(SamplerConfig=dict, ThinkingConfig=dict)
        for kind in ("answers", "check", "mac"):
            plan = settings("conversation", lm, 128, kind)
            self.assertEqual(plan.options["sampler_config"], {"top_k": 1, "temperature": 0.0})
            self.assertEqual((plan.send or plan.options)["max_output_tokens"], 128)
            self.assertEqual(plan.record, {"top_k": 1, "temperature": 0.0, "max_output_tokens": 128,
                                           ("enable_speculative_decoding" if kind == "mac" else "enable_thinking"): False})
            build_summary.check_engine_settings({"conditions": {"engineSettings": plan.record}}, kind)

    def test_request(self):
        plan = settings("request", "matrix", "hello\n", thinking=False, top_1=True)
        self.assertEqual(plan.options, dict(messages=[dict(role="user", content="hello")], stream=True,
                                            timings_per_token=True, cache_prompt=False, temperature=0, top_k=1,
                                            repeat_penalty=1.0, chat_template_kwargs={"enable_thinking": False}))
        self.assertEqual(plan.record, dict(stream=True, cache_prompt=False, temperature=0, top_k=1,
                                           repeat_penalty=1.0, enable_thinking=False))


if __name__ == "__main__":
    if sys.argv[1:] == ["--renew"]:
        PRINTS.write_text("".join(f"{site} {digest}\n" for site, digest in fingerprints()))
    else:
        unittest.main()
