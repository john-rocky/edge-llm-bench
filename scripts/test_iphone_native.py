"""Attached iPhone matrix runner and record reconciliation regressions."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import record_conditions
from import_iphone_native import console_name, reconcile

os.environ["HF_HUB_OFFLINE"] = "1"      # the files here are made up: no run asks the Hub about one

SCRIPTS = Path(__file__).resolve().parent
TASK = "native-benchmark-1024x256"
RUNNER = ("bench_matrix_iphone.sh", "lib/matrix_common.sh", "validate_cells.py", "cell_gate.py", "import_native_benchmark.py",
          "import_iphone_native.py", "phone_host_gate.py", "iphone_screen.py", "iphone_store.py", "prefetch_models.py",
          "which_unit.py", "device_ids.py", "measured_files.py", "record_conditions.py", "model_bits.py", "bench_common.py",
          "list_copy.py", "stored_reply.py", "run_flags.py", "../android/bench/parsers.py")

# Stand-in for 'devicectl device': the app writes files while launched, while
# host files only appear on copy. The last call's second file appears one pull late.
FAKE_DEVICE = r'''
from datetime import datetime, timezone
import json, os, pathlib, shutil, sys, uuid
args = sys.argv[1:]
phone = pathlib.Path(os.environ["FAKE_RESULTS"])
def arg(key):
    return args[args.index(key) + 1]
if "files" in args:
    with open(os.environ["FAKE_LISTED"], "a") as seen:
        seen.write("listed\n")
    when = lambda f: datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    rows = [dict(relativePath=f.name, resources=dict(isDirectory=False), metadata=dict(size=f.stat().st_size, lastModDate=when(f)))
            for f in phone.glob("*.json")]
    pathlib.Path(arg("-j")).write_text(json.dumps(dict(result=dict(files=rows))))
    for f in phone.glob("*.late"):
        f.rename(f.with_suffix(".json"))
elif "info" in args:
    print("OS Version: fixture")
elif "--check-native-prompt" in args:
    turn = len(list(phone.parent.glob("probe-*")))
    (phone.parent / f"probe-{turn}").touch()
    said = {"old": (2, "YARDSTICK_FATAL missing --runtime"), "new": (0, "YARDSTICK_SUPPORT native-prompt"),
            "locked": (1, "ERROR: The operation couldn't be completed. (com.apple.dt.CoreDeviceError error 4016.)"),
            "slow": (124, "Launched application with app.of.the.test bundle identifier.")}
    answers = os.environ.get("FAKE_PROBES", "new").split()
    code, words = said[answers[min(turn, len(answers) - 1)]]
    print(words)
    sys.exit(code)
elif "launch" in args:
    rt, task, model = arg("--runtime"), arg("--task"), arg("--model-id")
    assert "--litert-native-benchmark" not in args
    if "cpu" in args:
        rt += "-cpu"
    if rt == "core-ai":
        rt += "-ane"
    n = int(arg("--runs"))
    # like the app: beside the models of its build it knows those of the list in its Documents
    known = phone.parent / "Documents/models/extra-catalog.json"
    if model.startswith("beyond/") and model not in [m["id"] for m in (
            json.loads(known.read_text()).get(arg("--runtime"), []) if known.exists() else [])]:
        print(f"YARDSTICK_FATAL model={model} not_in_catalog runtime={rt}")
        sys.exit(0)
    turn = len(list(phone.parent.glob("launch-*")))
    (phone.parent / f"launch-{turn}").touch()
    if str(turn) in os.environ.get("FAKE_SILENT", "").split():
        import time
        print("YARDSTICK_METAL_DEVICE name=fixture", flush=True)
        time.sleep(60)
    if not task.startswith("native-"):
        print(f"YARDSTICK_BEGIN runtime={rt} model={model} task={task} runs={n}")
    if "--coreai-native-benchmark" in args:     # its lines are imported from the console
        print(f"YARDSTICK_BEGIN native_benchmark runtime=core-ai model={model} prefill=1024 decode=256 trials={n}")
        for trial in range(n):
            print(f"YARDSTICK_NATIVE_OK runtime=core-ai trial={trial} cold={int(trial == 0)} trials={n} prefill_tokens=1024 "
                  "prefill_tok_s=900 decode_tokens=256 decode_tok_s=30 context_tokens=2048 harness=2026-07-30-protocol-r4")
        sys.exit()
    if task.startswith("native-"):
        print(f"YARDSTICK_BEGIN native_benchmark runtime={rt} model={model} prefill=1024 decode=256 runs={n}")
    for run in range(1, n+1):
        now = datetime.now(timezone.utc)
        stamp = now.isoformat(timespec="milliseconds").replace("+00:00", "Z").replace(":", "-")
        file = phone / f"{rt}_{model.replace('/', '_')}_{task}_{stamp}.json"
        prefill, decode = 1234 + run, 45 + run
        row = dict(schemaVersion=1, id=str(uuid.uuid4()), runtime=rt, engineVersion=f"fixture-{rt}",
                   model=dict(id=model, quantization="fixture recipe", hfRepoId=model, primaryFile="" if rt == "mlx-swift" else "m.gguf"),
                   modelRevision="a" * 40, device=dict(modelIdentifier="iPhone19,2", processorCount=6),
                   task=task, timestamp=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                   metrics=dict(coldRun=run == 1, promptTokenCount=1024, generatedTokenCount=256,
                                promptTokensPerSecond=prefill, decodeTokensPerSecond=decode, contextTokensConfigured=2048,
                                harnessStamp="2026-07-30-protocol-r4"))
        if task.startswith("native-"):
            row["conditions"] = dict(run=run, runs=n, instrument="fixture")
            print(f"YARDSTICK_NATIVE_OK runtime={rt} run={run} runs={n} cold={int(run == 1)} "
                  f"prefill_tokens=1024 prefill_tok_s={prefill} decode_tokens=256 decode_tok_s={decode}")
        if rt == "litert-lm-cpu" and run == 2:
            file = file.with_suffix(".late")
        file.write_text(json.dumps(row))
        # ResultStore names its records at millisecond resolution.
        import time
        time.sleep(0.003)
    if rt == "llama.cpp":
        sys.exit(134)
elif args[1:4] == ["device", "copy", "to"]:
    with open(phone.parent / "sent", "a") as seen:
        seen.write(arg("--domain-identifier") + " " + arg("--destination") + "\n")
    if os.environ.get("FAKE_REFUSES"):
        sys.exit("ERROR: The copy to Somebody's iPhone failed.")
    (phone.parent / arg("--destination")).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(arg("--source"), phone.parent / arg("--destination"))
elif "copy" in args and arg("--source").startswith("Documents/results/"):
    shutil.copy2(phone / arg("--source").rpartition("/")[2], arg("--destination"))
elif "copy" in args and arg("--source") != "Documents/results":
    at = "Documents/CoreAIModels/stock_qwen3_0_6b_ctx2048/"
    files = {at + "metadata.json": b'{"assets": {"main": "m.aimodel"}}', at + "m.aimodel/main.hash": bytes.fromhex("c" * 64)}
    pathlib.Path(arg("--destination")).write_bytes(files[arg("--source")])
elif "copy" in args:
    with open(os.environ["FAKE_LISTED"], "a") as seen:
        seen.write("the whole folder\n")
    for f in phone.glob("*.json"):
        shutil.copy2(f, pathlib.Path(arg("--destination")) / f.name)
else:
    sys.exit(2)
'''


class TaskBackend(unittest.TestCase):
    def test_native_prompt_commands(self):
        """Compare the same row with and without the option, stopping at each program launch."""
        from unittest.mock import patch
        import linux_launch
        import run_campaign
        import run_windows_matrix as windows
        import run_windows_pc
        import validate_cells
        import windows_package
        sys.path.insert(0, str(SCRIPTS.parent / "ios/ddp"))
        self.addCleanup(sys.path.pop, 0)
        import run_ddp_ios_matrix as ios

        for bad in (f"mac llama.cpp org/m {TASK} native-prompt=text", "ios litert-lm org/m short-chat native-prompt=text",
                    f"android litert-lm org/m {TASK} native-prompt=other"):
            with self.assertRaisesRegex(ValueError, "native-prompt="):
                validate_cells.parse_line(bad)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            matrix, program = path / "test.cells", path / "app"
            env = dict(os.environ, BENCH_UDID="fixture", CAMPAIGN="fixture", TMPDIR=temp, ROUNDS="1",
                       DRY_RUN="1", DRY_RUN_PLAN="", BENCH_GATE_DEADLINE="", CATALOG_JSON="",
                       YS_BIN=str(program), IPHONE_APP_BIN=str(program))
            for runner, plat in (("iphone", "ios"), ("mac", "mac")):
                head = f"{plat} litert-lm org/m {TASK} runs=4 context-tokens=2048"
                matrix.write_text(f"{head}\n{head} native-prompt=text\n")
                cmd = ["bash", str(SCRIPTS / f"bench_matrix_{runner}.sh"), "run", str(matrix)]
                for supported in (True, False):
                    program.write_text("#!/bin/sh\n" + ("# --native-prompt\n" if supported else ""))
                    program.chmod(0o755)
                    result = subprocess.run(cmd + (["--dry-run"] if plat == "mac" else []), env=env, capture_output=True, text=True, timeout=120)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    launches = [line.split(" --output ")[0] for line in result.stdout.splitlines()
                                if line.startswith("DRY-RUN ") and "--runtime " in line]
                    self.assertEqual(len(launches), 1 + supported, result.stdout + result.stderr)
                    self.assertNotIn("--native-prompt", launches[0])
                    if supported:
                        self.assertEqual(launches[1], launches[0] + " --native-prompt text")
                        if plat == "mac":
                            import dashboard_job
                            names = [Path(line.split("--output ")[1]).name for line in result.stdout.splitlines() if "--output " in line]
                            self.assertEqual(names, [dashboard_job.mac_capture_name(c) for c in dashboard_job.load_cells(matrix)])
                        else:
                            self.assertIn(f"console_litert-lm_org_m_{TASK}.txt", result.stdout)
                            self.assertIn(f"console_litert-lm_org_m_{TASK}_prompt-text.txt", result.stdout)
                    else:
                        self.assertIn("update " + ("yardstick" if plat == "mac" else "BenchmarkApp"), result.stderr)

                matrix.write_text(f"{head} turns=pair\n{head} turns=pair native-prompt=text\n")
                program.write_text("#!/bin/sh\n# --native-prompt\n")
                result = subprocess.run(cmd + (["--dry-run"] if plat == "mac" else []), env=env, capture_output=True, text=True, timeout=120)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                modes = ["--native-prompt text" in line for line in result.stdout.splitlines()
                         if line.startswith("DRY-RUN ") and "--runtime " in line]
                self.assertEqual(modes, [False, True, True, False])

            def commands(text):
                opt = {"native-prompt": "text"} if text else {}
                cell = ios.IosCell("litert-lm", "org/m", TASK, opt, ())
                yield ios.run_ddp_ios_lm.yardstick_args("org/m", TASK, 4, 2048, "gpu", cell.runtime, cell.app_args)
                android = dict(runtime=cell.runtime, model_id=cell.model_id, task=TASK,
                               opts={"backend": "gpu", "context-tokens": "2048", "file": "m.litertlm", **opt})
                yield run_campaign.planned_command(android)[0].split()
                matrix.write_text(f"windows litert-lm org/m {TASK} backend=cpu context-tokens=2048 regime=warm"
                                  + (" native-prompt=text" if text else "") + "\n")
                win, = windows.load_rows([matrix])
                yield windows.lab_args(win, "m.litertlm", None)
                yield windows_package.launch(win, "m.litertlm", None, 4, {"folder": "pkg"}, "cache")["args"]
                how = {"nativePrompt": "text"} if text else {}
                with patch.object(run_windows_pc, "start_engine", side_effect=InterruptedError) as launch:
                    with self.assertRaises(InterruptedError):
                        run_windows_pc.litert_runs(None, path / "m", dict(task=TASK, on="GPU", **how),
                                                   None, path / f"pc{text}", None)
                    yield launch.call_args.args[0]
                with patch.object(linux_launch, "gate"), patch.object(linux_launch, "program_ticks"), \
                        patch.object(linux_launch.cpu_weights, "folder", return_value=path), \
                        patch.object(linux_launch, "Popen", side_effect=InterruptedError) as launch:
                    with self.assertRaises(InterruptedError):
                        linux_launch.launch(path, f"linux{text}", "litert-lm", "litert-lm-cpu", path / "m", {"sha256": "a"},
                                            TASK, dict(cpusAllowedList="0", cpuThreads=1, **how), {}, None,
                                            {"artifact_sha256": "b"}, (path, "v0.21.0"), 1)
                    yield launch.call_args.args[0]

            cache = linux_launch.cpu_weights.folder
            key = ("v1", "engine", "a" * 64)
            self.assertEqual(cache(*key), cache(*key, None))
            self.assertNotEqual(cache(*key), cache(*key, "text"))
            package = ({"sha256": "a" * 64}, "m.litertlm")
            self.assertNotEqual(windows_package.cache_name(*package), windows_package.cache_name(*package, native_prompt="text"))
            before, after = list(commands(False)), list(commands(True))
            for i, (old, new) in enumerate(zip(before, after)):
                if i in (1, 2):
                    file, = [word for word in new if word.startswith("--input_prompt_file=")]
                    self.assertTrue(file.endswith(TASK + ".txt"))
                    new.remove(file)
                    if i == 1:   # a link to the same Android model, with its own weight cache
                        model, = [word for word in new if word.startswith("--model_path=")]
                        self.assertTrue(model.endswith("_prompt-text.litertlm"))
                        new[new.index(model)] = model.removesuffix("_prompt-text.litertlm")
                else:
                    at = new.index("--native-prompt-file" if i == 3 else "--native-prompt")
                    self.assertEqual(new[at + 1], f"{{job}}\\prompts\\{TASK}.txt" if i == 3 else "text")
                    del new[at:at + 2]
                self.assertEqual(old, new)

    def test_native_prompt_records(self):
        import import_native_benchmark as native
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "native.log"
            for suffix in ("", "+text-prompt"):
                log.write_text("YARDSTICK_NATIVE_OK runtime=litert-lm run=1 runs=1 prefill_tokens=1024 decode_tokens=256 "
                               f"harness=r4+litert-one-engine+litert-top1{suffix}\n")
                rec, = native.parse(log)
                like = {"runtime": "litert-lm", "model": {"id": "org/m"}}
                row = native.to_schema_v1(rec, log, like, "2026-01-01T00:00:00Z", 1, "test")
                self.assertEqual(row["conditions"].get("nativePrompt"), "text" if suffix else None)
                self.assertEqual(row["metrics"]["harnessStamp"], "r4+litert-one-engine+litert-top1" + suffix)

    def test_mlx_prompt_step(self):
        import validate_cells

        for bad in ("ios mlx-swift org/m short-chat mlx-native-step=256", f"mac llama.cpp org/m {TASK} mlx-native-step=package",
                    f"mac mlx-swift org/m {TASK} mlx-native-step=1024", f"ios mlx-swift org/m {TASK} mlx-native-step=0"):
            with self.assertRaisesRegex(ValueError, "mlx-native-step="):
                validate_cells.parse_line(bad)
        with tempfile.TemporaryDirectory() as temp:
            matrix = Path(temp) / "test.cells"
            env = dict(os.environ, BENCH_UDID="fixture", CAMPAIGN="fixture", TMPDIR=temp, ROUNDS="1",
                       DRY_RUN="1", DRY_RUN_PLAN="", BENCH_GATE_DEADLINE="", CATALOG_JSON="")
            env.pop("MLX_SDPA_D512_MIN_KL", None)
            for runner, plat in (("iphone", "ios"), ("mac", "mac")):
                matrix.write_text(f"{plat} mlx-swift org/Gemma-4-E2B-it-4bit {TASK}\n"
                                  f"{plat} mlx-swift org/m native-benchmark-2048x256 mlx-native-step=256\n"
                                  f"{plat} mlx-swift org/m short-chat\n"
                                  f"{plat} llama.cpp org/Gemma-4-E2B-it-4bit {TASK}\n")
                cmd = ["bash", str(SCRIPTS / f"bench_matrix_{runner}.sh"), "run", str(matrix)]
                result = subprocess.run(cmd + (["--dry-run"] if plat == "mac" else []), env=env, capture_output=True, text=True, timeout=120)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                launches = [line for line in result.stdout.splitlines() if line.startswith("DRY-RUN ") and "--runtime " in line]
                self.assertEqual(len(launches), 4, result.stdout)
                self.assertEqual([line.count("--mlx-native-step") for line in launches], [1, 1, 0, 0])
                self.assertIn("--mlx-native-step package", launches[0])
                self.assertIn("--mlx-native-step 256", launches[1])
                setting = "MLX_SDPA_D512_MIN_KL=1000000"
                self.assertEqual([setting in line for line in launches], [plat == "mac", False, False, False])
                if plat == "mac":
                    self.assertIn("--mlx-native-benchmark 1024x256", launches[0])
            # a program from before the option takes it only where the list names a step
            program = Path(temp) / "yardstick"
            for words, passed in (("", [0, 1, 0, 0]), ("# --mlx-native-step", [1, 1, 0, 0])):
                program.write_text(f"#!/bin/sh\n{words}\n")
                program.chmod(0o755)
                result = subprocess.run([*cmd, "--dry-run"], env=dict(env, YS_BIN=str(program)), capture_output=True, text=True, timeout=120)
                launches = [line for line in result.stdout.splitlines() if line.startswith("DRY-RUN ") and "--runtime " in line]
                self.assertEqual([line.count("--mlx-native-step") for line in launches], passed, result.stdout + result.stderr)
                self.assertNotIn("MLX_SDPA_D512_MIN_KL", result.stdout)        # its records could not name the variable
            program.write_text("#!/bin/sh\n# mlx-sdpa-d512-min-kl-\n")
            result = subprocess.run([*cmd, "--dry-run"], env=dict(env, YS_BIN=str(program)), capture_output=True, text=True, timeout=120)
            self.assertIn("MLX_SDPA_D512_MIN_KL=1000000", result.stdout, result.stderr)

    def test_sampler_turns(self):
        import dashboard_job
        import validate_cells

        for bad in ("ios llama.cpp org/m short-chat", "android litert-lm org/m short-chat backend=gpu",
                    "mac litert-lm org/m short-chat backend=npu", "mac litert-lm org/m endurance-chat-10m"):
            with self.assertRaisesRegex(ValueError, "sampler="):
                validate_cells.parse_line(bad + " sampler=top1")
        with self.assertRaisesRegex(ValueError, "sampler="):
            validate_cells.parse_line("ios litert-lm org/m short-chat sampler=random")
        with tempfile.TemporaryDirectory() as temp:
            matrix, plan = Path(temp) / "test.cells", Path(temp) / "plan.tsv"
            plan.write_text("litert-lm org/m short-chat\t60\tHOT serious\n")
            env = dict(os.environ, BENCH_UDID="fixture", CAMPAIGN="fixture", TMPDIR=temp, ROUNDS="1",
                       DRY_RUN="1", DRY_RUN_PLAN=str(plan), BENCH_GATE_DEADLINE="", CATALOG_JSON="")
            for runner, plat in (("iphone", "ios"), ("mac", "mac")):
                head = f"{plat} litert-lm org/m short-chat context-tokens=2048 turns=chat"
                matrix.write_text("".join(f"{head} sampler={pick}\n" for pick in ("file", "top1")))
                cmd = ["bash", str(SCRIPTS / f"bench_matrix_{runner}.sh"), "run", str(matrix)]
                result = subprocess.run(cmd + (["--dry-run"] if plat == "mac" else []), env=env, capture_output=True, text=True, timeout=120)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                lines = result.stdout.splitlines()
                picks = [line.split("--litert-sampler ")[1].split()[0] for line in lines if line.startswith("DRY-RUN ") and "--litert-sampler " in line]
                self.assertEqual(picks, ["file", "top1", "top1", "file"])
                if plat == "mac":
                    names = [Path(line.split("--output ")[1]).name for line in lines if "--output " in line]
                    cells = dashboard_job.load_cells(str(matrix))
                    self.assertEqual(names, [dashboard_job.mac_capture_name(c) for c in cells + cells[::-1]])
                else:
                    names = [Path(line.split(": ")[1]).name for line in lines if line.startswith("DRY-RUN console: ")]
                    self.assertEqual(result.stdout.count("no gate retry "), 4)
                self.assertEqual(len(set(names)), 2)
                self.assertEqual(names, names[::-1])

    def test_llama_backend_arguments_and_record_runtime(self):
        with tempfile.TemporaryDirectory() as temp:
            matrix = Path(temp) / "test.cells"
            matrix.write_text(
                "ios llama.cpp org/m short-chat runs=3 backend=cpu\n"
                "ios llama.cpp org/m short-chat runs=3\n"
                "ios llama.cpp org/m short-chat runs=3 backend=gpu\n"
            )
            env = dict(os.environ, BENCH_UDID="fixture", CAMPAIGN="fixture", TMPDIR=temp,
                       DRY_RUN="1", DRY_RUN_PLAN="", BENCH_GATE_DEADLINE="", CATALOG_JSON="")
            result = subprocess.run(["bash", str(SCRIPTS / "bench_matrix_iphone.sh"), "run", str(matrix)],
                                    env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            lines = result.stdout.splitlines()
            app_args = [line.split(" -- ", 1)[1].split() for line in lines
                        if line.startswith("DRY-RUN xcrun devicectl device process launch ")]
            record_runtimes = [line.removeprefix("DRY-RUN record runtime: ") for line in lines
                               if line.startswith("DRY-RUN record runtime: ")]
            base_args = "--yardstick-autorun --runtime llama.cpp --model-id org/m --task short-chat --runs 3".split()
            self.assertEqual(app_args, [base_args + ["--llama-backend", "cpu"], base_args,
                                        base_args + ["--llama-backend", "gpu"]])
            self.assertEqual(record_runtimes, ["llama.cpp-cpu", "llama.cpp", "llama.cpp"])

    def test_a_line_for_another_release_is_refused_before_the_phone_is_touched(self):
        """The phone has one app. A beside= line that ran would be the installed version once more, and nothing would say so."""
        line = "ios litert-lm org/m short-chat runs=3"
        # Validation checks the whole list, even rows excluded for this run. A comment is never a row.
        for cells, refused in ((f"{line}\n{line} beside=v0.0.1\n", True),
                               (f"{line}\n{line} beside=v0.0.1 exclude=not-now\n", True),
                               (f"{line}   # beside=v0.0.1 later\n", False)):
            with self.subTest(refused=refused), tempfile.TemporaryDirectory() as temp:
                matrix = Path(temp) / "test.cells"
                matrix.write_text(cells)
                env = dict(os.environ, BENCH_UDID="fixture", CAMPAIGN="fixture", TMPDIR=temp,
                           DRY_RUN="1", DRY_RUN_PLAN="", BENCH_GATE_DEADLINE="", CATALOG_JSON="")
                result = subprocess.run(["bash", str(SCRIPTS / "bench_matrix_iphone.sh"), "run", str(matrix)],
                                        env=env, capture_output=True, text=True, timeout=120)
                said = result.stdout + result.stderr
                self.assertEqual(result.returncode, 1 if refused else 0, said)
                self.assertEqual("devicectl" in result.stdout, not refused, said)
                self.assertEqual("an ios row takes no beside=" in result.stdout, refused, said)


    def test_a_loop_in_a_hot_capture(self):
        """The hot capture is measured again; the loop of the one that stands is flagged, and nothing is measured for it."""
        with tempfile.TemporaryDirectory() as temp:
            matrix, plan = Path(temp) / "test.cells", Path(temp) / "plan.tsv"
            matrix.write_text("ios llama.cpp org/m short-chat runs=3\nios llama.cpp org/n short-chat runs=3\n")
            plan.write_text("llama.cpp org/m short-chat\t60\tHOT fair,fair,fair\t60\tDEGENERATE 3\n"
                            "llama.cpp org/n short-chat\t60\tDEGENERATE 2\t60\tOK\n")
            env = dict(os.environ, BENCH_UDID="fixture", CAMPAIGN="fixture", TMPDIR=temp,
                       DRY_RUN="1", DRY_RUN_PLAN=str(plan), BENCH_GATE_DEADLINE="", CATALOG_JSON="")
            result = subprocess.run(["bash", str(SCRIPTS / "bench_matrix_iphone.sh"), "run", str(matrix)],
                                    env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout.count("re-run once ==="), 1, result.stdout)
            folder = next(line.split(": ", 1)[1] for line in (result.stdout + result.stderr).splitlines()
                          if line.startswith("DRY-RUN campaign dir"))
            flagged = [line for line in Path(folder, "FLAGGED.txt").read_text().splitlines() if line]
            self.assertEqual([(line.split()[2], line.split("verdict='")[1].split("'")[0]) for line in flagged],
                             [("org/m", "DEGENERATE 3"), ("org/n", "DEGENERATE 2")])


class AttachedNative(unittest.TestCase):
    def test_a_good_benchmark_without_a_chat_record_is_imported(self):
        """The short chat of a model fails (its engine is not created) while its native benchmark runs: the record takes
        the phone and the engine from another model of the same arm, the model from the catalog. The lines are those of a
        build that printed no runtime= yet: LiteRT-LM on the GPU, never the CPU arm."""
        for arm, want in (("litert-lm", 2), ("litert-lm-cpu", 0)):
            with tempfile.TemporaryDirectory() as temp:
                campaign = Path(temp)
                (campaign / "device-jsonl").mkdir()
                (campaign / "device-jsonl" / "mate.json").write_text(json.dumps(dict(
                    schemaVersion=1, runtime=arm, engineVersion="v0.18.0", model=dict(id="org/mate", quantization="Q8"),
                    device=dict(modelIdentifier="iPhone18,1"), task="short-chat", timestamp="2026-10-20T09:39:43Z",
                    metrics={}, conditions={})))
                log = console_name(arm.removesuffix("-cpu"), "org/m", TASK)
                (campaign / "native_launches.tsv").write_text("\t".join(
                    ("2026-10-20T10:05:28Z", "2026-10-20T10:14:26Z", arm, "org/m", TASK, "2", "2", "0")) + "\n")
                (campaign / log).write_text("YARDSTICK_BEGIN native_benchmark model=org/m prefill=1024 decode=256 "
                    "context_tokens=2048 runs=2\n" + "".join(
                    f"YARDSTICK_NATIVE_OK run={i} runs=2 cold={int(i == 1)} prefill_tokens=1024 prefill_tok_s={1000 + i} "
                    f"decode_tokens=256 decode_tok_s={30 + i} context_tokens=2048\n" for i in (1, 2)))
                with contextlib.redirect_stdout(io.StringIO()) as said:
                    reconcile(campaign, catalog={"litert-lm": [dict(id="org/m", quantization="int4", primaryFile="m.litertlm")]})
                made = [json.loads(p.read_text()) for p in sorted((campaign / "app-path-native").glob("*.json"))]
                self.assertEqual([(r["runtime"], r["model"]["id"], r["model"]["quantization"], r["engineVersion"],
                                   r["metrics"]["decodeTokensPerSecond"]) for r in made],
                                 [(arm, "org/m", "int4", "v0.18.0", 30.0 + i) for i in (1, 2)][:want], said.getvalue())

    def test_replay_partial_records_for_each_arm(self):
        with tempfile.TemporaryDirectory() as temp:
            campaign = Path(temp)
            store = campaign / "device-jsonl"
            store.mkdir()
            journal = []
            originals = []
            arms = ("llama.cpp", "llama.cpp-cpu", "mlx-swift", "litert-lm", "litert-lm-cpu")
            for index, arm in enumerate(arms):
                start = f"2026-12-02T07:0{index}:00Z"
                end = start.replace("00Z", "15Z")
                log = console_name(arm, "org/m", TASK)
                journal.append("\t".join((start, end, arm, "org/m", TASK, "2", "2", "0", log)))
                (campaign / log).write_text(f"YARDSTICK_BEGIN native_benchmark runtime={arm} model=org/m "
                    "prefill=1024 decode=256 runs=2\n" + "".join(
                    f"YARDSTICK_NATIVE_OK runtime={arm} run={i} runs=2 cold={int(i == 1)} prefill_tokens=1024 "
                    f"decode_tokens=256 prefill_tok_s={1700+i} decode_tok_s={60+i} pass_state=after_a_full_pass"
                    + (" harness=r4+litert-one-engine" if arm.startswith("litert-lm") else "") + "\n" for i in (1, 2)))
                for i in (1, 2):
                    stamp = start.replace("00Z", f"0{i}Z")
                    filename = stamp.replace(":", "-").replace("Z", ".012Z")
                    path = store / f"{arm}_org_m_{TASK}_{filename}.json"
                    record = dict(schemaVersion=1, id=f"fixture-{arm}-{i}", timestamp=stamp, runtime=arm,
                                  engineVersion=f"pin-{arm}", model=dict(id="org/m", quantization="Q4"),
                                  device=dict(modelIdentifier="iPhone19,2", batteryLevel=0.8),
                                  task=TASK, conditions=dict(instrument="fixture", run=i, runs=2),
                                  metrics=dict(coldRun=i == 1, promptTokenCount=1024, generatedTokenCount=256,
                                               promptTokensPerSecond=1700+i, decodeTokensPerSecond=60+i))
                    if i == 1:
                        record["model"].update(hfRepoId="org/files", primaryFile="m.bin", sha256="d" * 64)
                        record["modelRevision"] = "a" * 40
                        path.write_text(json.dumps(record))
                    else:
                        originals.append((path, record))
            (campaign / "native_launches.tsv").write_text("\n".join(journal) + "\n")
            with contextlib.redirect_stdout(io.StringIO()) as audit:
                reconcile(campaign)
            self.assertEqual(audit.getvalue().count("records=1/2 missing=1"), 5)
            out = campaign / "app-path-native"
            fallbacks = {p: p.read_bytes() for p in out.glob("*.json")}
            self.assertEqual(len(fallbacks), 5)
            for data in fallbacks.values():
                row = json.loads(data)
                self.assertEqual(row["engineVersion"], "pin-" + row["runtime"])
                self.assertEqual((row["model"]["hfRepoId"], row["model"]["file"], row["modelRevision"], row["model"]["sha256"]),
                                 ("org/files", "m.bin", "a" * 40, "d" * 64))
                self.assertEqual(row["conditions"]["run"], 2)
                self.assertEqual(row["conditions"]["passState"], "after a full pass")
                one = row["runtime"].startswith("litert-lm")
                self.assertEqual("on one engine" in row["conditions"]["instrument"], one)
                self.assertEqual("enginePackage" in row["conditions"], one)
                self.assertEqual(row["metrics"]["decodeTokensPerSecond"], 62)
                self.assertNotIn("batteryLevel", row["device"])
            with contextlib.redirect_stdout(io.StringIO()):
                reconcile(campaign)
                self.assertEqual({p: p.read_bytes() for p in out.glob("*.json")}, fallbacks)
                for path, record in originals:
                    path.write_text(json.dumps(record))
                reconcile(campaign)
            self.assertFalse(list(out.glob("*.json")))
            self.assertEqual(len(list(store.glob("*.json"))), 10)

    def test_last_native_cells_partial_fallback_and_final_pull(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            scripts = root / "scripts"
            (scripts / "lib").mkdir(parents=True)
            (root / "android/bench").mkdir(parents=True)
            for f in RUNNER:
                shutil.copy2(SCRIPTS / f, scripts / f)
            swift = "ios/BenchmarkApp/Sources/Runtimes/CoreAIRuntime.swift"
            (root / swift).parent.mkdir(parents=True)
            shutil.copy2(SCRIPTS.parent / swift, root / swift)      # it names the folder of each Core AI bundle
            phone = root / "phone"
            phone.mkdir()
            for exe, body in (("xcrun", f"#!{sys.executable}\n" + FAKE_DEVICE),
                              ("gtimeout", "#!/bin/sh\nshift 2\nexec \"$@\"\n")):
                path = root / exe
                path.write_text(body)
                path.chmod(0o755)
            snapshot = root / "hub/models--org--m/snapshots" / ("a" * 40)
            snapshot.mkdir(parents=True)
            (snapshot.parents[1] / "blobs").mkdir()
            (snapshot / "m.gguf").symlink_to(snapshot.parents[1] / "blobs" / ("b" * 64))
            matrix = root / "test.cells"
            matrix.write_text("ios mlx-swift org/m short-chat runs=1 anchor=1\n" +
                              "".join(f"ios {rt} org/m {TASK} runs=2 {backend}\n" for rt, backend in
                                      (("llama.cpp", ""), ("llama.cpp", "backend=cpu"), ("mlx-swift", ""),
                                       ("litert-lm", ""), ("litert-lm", "backend=cpu"))) +
                              "".join(f"ios core-ai core-ai/qwen3-0.6b-stock-ctx2048 {task} runs=2 backend=ane\n" for task in ("short-chat", TASK)))
            # a measurement runs on the host all the while: the wait tool would never return
            asked, listed = root / "asked", root / "listed"
            tool = root / "quiet_wait.py"
            tool.write_text(f"import pathlib, time\npathlib.Path({str(asked)!r}).touch()\ntime.sleep(600)\n")
            identifiers = root / "ids.json"
            udid = "00008110-123456789ABCDEF0"
            identifiers.write_text(json.dumps({"phone": {"coredevice": "fixture", "udid": udid}}))
            ranks = root / "ranks"
            ranks.write_text("slot 0-24 0-60\n")
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
                       BENCH_UDID="fixture", CAMPAIGN="fixture", TMPDIR=temp, DRY_RUN="0", FAKE_LISTED=str(listed),
                       EDGE_LLM_BENCH_DEVICE_IDS=str(identifiers),
                       BASE_COOLDOWN="0", THERMAL_COOLDOWN="0", FAKE_RESULTS=str(phone),
                       BENCH_PHONE_WAIT_TOOL=str(tool), QUIET_RANKS=str(ranks), BENCH_PHONE_RELEASE_BY="",
                       HF_HUB_CACHE=str(root / "hub"), HF_HUB_OFFLINE="1")
            result = subprocess.run(["bash", str(scripts / "bench_matrix_iphone.sh"), "run", str(matrix)],
                                    env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(asked.exists(), "the phone waited for the host's measurement window")
            self.assertEqual({"listed"}, set(listed.read_text().splitlines()), "only the new records come from the phone")
            self.assertFalse([p.name for p in root.glob("tmp.*") if p.is_file()], "a file of the pull is left behind")
            out = root / "results/raw/fixture"
            self.assertTrue((out / "native_pull.log").is_file(), result.stdout + result.stderr)
            self.assertIn("cells: test.cells", (out / "session_provenance.txt").read_text().splitlines())
            self.assertEqual((out / "list.cells").read_text(), matrix.read_text().replace(" \n", "\n"), "the rows as they were run")
            audit = (out / "native_pull.log").read_text()
            self.assertIn("litert-lm-cpu org/m " + TASK + " records=1/2 missing=1", audit)
            self.assertIn("NATIVE_IMPORTED", audit)
            self.assertIn("litert-lm-cpu org/m " + TASK + " records=2/2 missing=0", audit)
            bundled = [json.loads(f.read_text()) for folder in ("app-path-native", "device-jsonl") for f in (out / folder).glob("*core-ai*.json")]
            self.assertEqual([(r["model"]["sha256"], r["provenance"]["modelShaSource"], record_conditions.missing(r)) for r in bundled],
                             [("c" * 64, "bundle", [])] * 4, result.stdout + result.stderr)
            self.assertEqual((out / "session_provenance.txt").read_text().count("core-ai bundle "), 1)
            self.assertFalse(list((out / "app-path-native").glob("*m_native*.json")))
            rows = [json.loads(f.read_text()) for f in (out / "device-jsonl").glob("*_native-*.json")]
            self.assertEqual(len(rows), 10)
            unit = hashlib.pbkdf2_hmac("sha256", udid.encode(), b"edge-llm-bench unit", 1_000_000).hex()[:10]
            self.assertEqual({r.get("unit") for r in rows + bundled}, {unit})
            self.assertEqual({(r["runtime"], r["conditions"]["run"]) for r in rows},
                             {(rt, i) for rt in ("mlx-swift", "llama.cpp", "llama.cpp-cpu",
                                                "litert-lm", "litert-lm-cpu") for i in (1, 2)})
            for r in rows:
                self.assertEqual(r["engineVersion"], "fixture-" + r["runtime"])
                self.assertEqual(r["conditions"].get("threads"), {"llama.cpp-cpu": 4, "litert-lm-cpu": "engine default"}.get(r["runtime"]))
                self.assertEqual(r["model"].get("sha256"), None if r["runtime"] == "mlx-swift" else "b" * 64)
            rows += [json.loads(f.read_text()) for f in (out / "device-jsonl").glob("*_m_short-chat_*.json")]
            self.assertEqual([record_conditions.missing(r) for r in rows], [[]] * 11)   # what session_check.py asks of them

    def test_a_launch_that_begins_nothing_ends_the_session(self):
        """The first launch of a session, or two in a row; one alone in the middle costs its own row only."""
        for silent, launches, lost in (("0", 1, "mlx-swift org/a short-chat"), ("1", 4, ""), ("1 2", 3, "litert-lm org/c " + TASK)):
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                scripts = root / "scripts"
                (scripts / "lib").mkdir(parents=True)
                (root / "android/bench").mkdir(parents=True)
                for f in RUNNER:
                    shutil.copy2(SCRIPTS / f, scripts / f)
                (root / "phone").mkdir()
                for exe, body in (("xcrun", f"#!{sys.executable}\n" + FAKE_DEVICE),
                                  ("gtimeout", "#!/bin/sh\nshift 2\nexec \"$@\"\n")):
                    (root / exe).write_text(body)
                    (root / exe).chmod(0o755)
                matrix = root / "test.cells"
                matrix.write_text("ios mlx-swift org/a short-chat runs=1 anchor=1\nios mlx-swift org/b short-chat runs=1\n"
                                  f"ios litert-lm org/c {TASK} runs=1\nios mlx-swift org/d short-chat runs=1\n")
                env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"], BENCH_UDID="fixture", CAMPAIGN="fixture",
                           TMPDIR=temp, DRY_RUN="0", FAKE_LISTED=str(root / "listed"), BASE_COOLDOWN="0", THERMAL_COOLDOWN="0",
                           FAKE_RESULTS=str(root / "phone"), FAKE_SILENT=silent, BENCH_SILENT_S="3", BENCH_PHONE_WAIT_TOOL="",
                           BENCH_PHONE_RELEASE_BY="")
                r = subprocess.run(["bash", str(scripts / "bench_matrix_iphone.sh"), "run", str(matrix)], env=env,
                                   capture_output=True, text=True, timeout=120)
                note = root / "results/raw/fixture/DEVICE_LOST.txt"
                said = note.read_text() if note.exists() else ""
                self.assertEqual((r.returncode, len(list(root.glob("launch-*")))), (0, launches), r.stdout + r.stderr)
                self.assertEqual(f"DEVICE_LOST after {lost}: the app was launched and began nothing in 3 s" in said, bool(lost), said)
                self.assertEqual(bool(said), bool(lost), said)
                self.assertTrue((root / "results/raw/fixture/summary.md").is_file(), "the session ends as any other")

    def text_rows(self, probes):
        """Three rows that ask for a text and one that does not, on a phone whose app answers the question so -> (how often it was asked, the
        models with a record, not_run's list of the others as {model: (why, when again)})"""
        import not_run
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "scripts/lib").mkdir(parents=True)
            (root / "android/bench").mkdir(parents=True)
            for f in RUNNER:
                shutil.copy2(SCRIPTS / f, root / "scripts" / f)
            (root / "phone").mkdir()
            for exe, body in (("xcrun", f"#!{sys.executable}\n" + FAKE_DEVICE), ("gtimeout", "#!/bin/sh\nwhile [ \"$1\" != xcrun ]; do shift; done\nexec \"$@\"\n")):
                (root / exe).write_text(body)
                (root / exe).chmod(0o755)
            rows = [f"ios litert-lm org/{m} {TASK} runs=1" + " native-prompt=text" * (m != "fill") for m in ("fill", "a", "b", "c")]
            (root / "test.cells").write_text("\n".join(rows) + "\n")
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"], BENCH_UDID="fixture", CAMPAIGN="fixture",
                       TMPDIR=temp, DRY_RUN="0", FAKE_LISTED=str(root / "listed"), BASE_COOLDOWN="0", THERMAL_COOLDOWN="0",
                       FAKE_RESULTS=str(root / "phone"), BENCH_PHONE_WAIT_TOOL="", BENCH_PHONE_RELEASE_BY="", FAKE_PROBES=probes)
            r = subprocess.run(["bash", str(root / "scripts/bench_matrix_iphone.sh"), "run", str(root / "test.cells")], env=env,
                               cwd="/", capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            made = {json.loads(p.read_text())["model"]["id"][4:] for p in (root / "results/raw/fixture/device-jsonl").glob("*.json")}
            skips = not_run.skip_lines((root / "results/raw/fixture/SKIPPED.txt").read_text().splitlines())
            listed = not_run.made([{"row": row, "cell": row, "names": ("litert-lm", "litert-lm-prompt-text"), "model": row.split()[2], "task": TASK,
                                    "beside": None, "regime": None, "anchor": False, "number": row.split()[2][4:] in made, "recorded": False,
                                    "runs": (1, 1)} for row in rows], [], skips, {}, True)
            return len(list(root.glob("probe-*"))), made, {d["row"].split()[2][4:]: (d["why"], d["again"]) for d in listed}

    def test_only_a_text_is_stopped_for_its_token_counts(self):
        """Without the option the app does what it did before: a pass with other counts is a record, and its readers judge it."""
        app = (SCRIPTS.parent / "ios/BenchmarkApp/Sources/BenchmarkApp.swift").read_text()
        guards = [part.split("else {")[0] for part in app.split("guard ") if "info.prefillTokenCount == spec.prefill" in part.split("else {")[0]]
        self.assertEqual(len(guards), 1)
        self.assertTrue(guards[0].startswith("MediaPipeRuntime.nativePrompt == .fill"), guards[0])

    def test_an_app_without_the_text_option_is_told_with_its_reason(self):
        import not_run
        old = not_run.TOO_OLD, not_run.NO
        self.assertEqual(self.text_rows("old"), (1, {"fill"}, {"a": old, "b": old, "c": old}))
        self.assertEqual(self.text_rows("new"), (1, {"fill", "a", "b", "c"}, {}))

    def test_a_launch_that_did_not_start_says_nothing_about_the_app(self):
        import not_run
        once, old = (not_run.NO_NUMBER, not_run.ONCE), (not_run.TOO_OLD, not_run.NO)
        self.assertEqual(self.text_rows("locked new"), (2, {"fill", "b", "c"}, {"a": once}))
        self.assertEqual(self.text_rows("slow locked old"), (3, {"fill"}, {"a": once, "b": once, "c": old}))

    def test_a_row_with_two_lines_has_the_first_reason_of_the_table(self):
        """The app did not answer in one round and was too old in the other, whichever came first: excused, and one more try."""
        import not_run
        row = f"ios litert-lm org/a {TASK} runs=4 native-prompt=text"
        silent, old = (f"SKIPPED litert-lm org/a {TASK} native-prompt=text reason={why} (x)" for why in (not_run.NO_ANSWER, not_run.WITHOUT_PROMPT))
        for lines, why, again in (([silent, old], not_run.TOO_OLD, not_run.ONCE), ([old, silent], not_run.TOO_OLD, not_run.ONCE),
                                  ([old, old], not_run.TOO_OLD, not_run.NO), ([silent, silent], not_run.NO_NUMBER, not_run.ONCE),
                                  ([f"SKIPPED litert-lm org/a {TASK} native-prompt=text reason=other", old], None, None)):
            with self.subTest(lines):
                got = not_run.made([{"row": row, "cell": "c", "names": ("litert-lm", "litert-lm-prompt-text"), "model": "org/a", "task": TASK, "beside": None,
                                     "regime": None, "anchor": False, "number": False, "recorded": False, "runs": (0, 4)}], [], not_run.skip_lines(lines), {}, True)
                self.assertEqual([(d["why"], d["again"]) for d in got], [(why, again)] if why else [])
                session = {"not_run": got, "cells_expected": 1, "cells_with_records": 0}
                self.assertEqual(not_run.due(session, not_run.ONCE), [row] if again == not_run.ONCE else [])
                self.assertEqual(not_run.unsaid(session), 0 if why == not_run.TOO_OLD else 1)

    def test_the_app_gets_the_list_of_the_models_its_build_does_not_name(self):
        """The rows of such models run once the app has the list; when the phone does not take it they stay out and the others
        run; a run without them sends nothing. What the phone said stays out of the campaign folder, which is committed."""
        named = {"_doc": "x", "llama.cpp": [dict(id="beyond/q.gguf")], "mlx-swift": [dict(id="beyond/q")]}
        rows = ("ios mlx-swift org/m short-chat runs=1 anchor=1\nios llama.cpp beyond/q.gguf short-chat runs=1\n"
                f"ios mlx-swift beyond/q {TASK} runs=1\nios mlx-swift org/m {TASK} runs=1\n")
        all_of = {("mlx-swift", "org/m", "short-chat"), ("llama.cpp", "beyond/q.gguf", "short-chat"),
                  ("mlx-swift", "beyond/q", TASK), ("mlx-swift", "org/m", TASK)}
        own = {r for r in all_of if r[1] == "org/m"}
        dest = "app.of.the.test Documents/models/extra-catalog.json\n"
        for name, cells, refuses, by_name, sent, want in (("sent", rows, "", False, dest, all_of), ("named", rows, "", True, dest, all_of),
                                                          ("refused", rows, "1", False, dest * 2, own),
                                                          ("not needed", rows.replace("beyond/", "org/"), "1", False, "", None)):
            with self.subTest(name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                (root / "scripts/lib").mkdir(parents=True)
                (root / "android/bench").mkdir(parents=True)
                for f in RUNNER:
                    shutil.copy2(SCRIPTS / f, root / "scripts" / f)
                (root / "phone").mkdir()
                (root / "models").mkdir()
                (root / "models/extra-catalog.json").write_text(json.dumps({} if by_name else named))
                (root / "models/own.json").write_text(json.dumps(named))
                for exe, body in (("xcrun", f"#!{sys.executable}\n" + FAKE_DEVICE),
                                  ("gtimeout", "#!/bin/sh\nshift 2\nexec \"$@\"\n")):
                    (root / exe).write_text(body)
                    (root / exe).chmod(0o755)
                (root / "test.cells").write_text(cells)
                env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"], BENCH_UDID="fixture", CAMPAIGN="fixture",
                           APP="app.of.the.test", TMPDIR=temp, DRY_RUN="0", FAKE_LISTED=str(root / "listed"), BASE_COOLDOWN="0",
                           THERMAL_COOLDOWN="0", FAKE_RESULTS=str(root / "phone"), BENCH_PHONE_WAIT_TOOL="",
                           BENCH_PHONE_RELEASE_BY="", FAKE_REFUSES=refuses)
                env.pop("BENCH_EXTRA_CATALOG", None)
                if by_name:
                    env["BENCH_EXTRA_CATALOG"] = "models/own.json"      # relative to the repo, as schedule.json has it
                r = subprocess.run(["bash", str(root / "scripts/bench_matrix_iphone.sh"), "run", str(root / "test.cells")], env=env,
                                   cwd="/", capture_output=True, text=True, timeout=120)
                said, out = r.stdout + r.stderr, root / "results/raw/fixture"
                self.assertEqual(r.returncode, 0, said)
                self.assertEqual((root / "sent").read_text() if (root / "sent").exists() else "", sent, said)
                made = [json.loads(p.read_text()) for p in (out / "device-jsonl").glob("*.json")]
                got = {(m["runtime"], m["model"]["id"], m["task"]) for m in made}
                self.assertEqual(got, want or {(rt, m.replace("beyond/", "org/"), t) for rt, m, t in all_of}, said)
                skipped = (out / "SKIPPED.txt").read_text()
                self.assertEqual(sorted(skipped.splitlines()), [] if not refuses or not sent else [
                    f"CELL_SKIP ios {rt} {m} {t} reason=the app did not get the list that names its model"
                    for rt, m, t in sorted(all_of - own)])
                self.assertEqual("Somebody" in said, name == "refused", said)
                for p in out.rglob("*"):
                    self.assertFalse(p.is_file() and "Somebody" in p.read_text(errors="replace"), p.name)


if __name__ == "__main__":
    unittest.main()
