#!/usr/bin/env python3
"""The conditions of Mac and iPhone records (scripts/record_conditions.py): what a runner adds, what the check asks for, and what
an old record's own session proves."""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import measured_files  # noqa: E402
import record_conditions as rc  # noqa: E402
import session_check  # noqa: E402

COMMIT = "a" * 40


def record(runtime="litert-lm", cold=False, task="short-chat", repo="org/model", file="model.litertlm", at="2026-12-30T00:00:00Z", **conditions):
    return {"schemaVersion": 1, "runtime": runtime, "task": task, "timestamp": at, "modelRevision": COMMIT,
            "model": {"id": repo, "hfRepoId": repo, "primaryFile": file, "quantization": "int4"},
            "device": {"modelIdentifier": "Mac16,9", "processorCount": 16},
            "metrics": {"harnessStamp": "2026-07-30-protocol-r4", "coldRun": cold, "contextTokensConfigured": 2048},
            **({"conditions": conditions} if conditions else {})}


class Folders(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        variables = mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(self.home / "hub"), "HF_HUB_OFFLINE": "1",
                                                  "BENCH_MODELS_DIR": str(self.home / "models")})
        variables.start()
        self.addCleanup(variables.stop)

    def test_fixed_length_prompt(self):
        task = "native-benchmark-1024x256"
        self.assertEqual(rc.read(record()).prompt, "")
        self.assertEqual(rc.read(record(task=task)).prompt, "one token, repeated")
        self.assertEqual(rc.read(record(task=task, nativePrompt="text")).prompt, "a text")
        self.assertEqual(rc.read(record(runtime="litert-lm-python", task=task)).prompt, '"How are you", truncated or zero-padded')
        for arm in ("llama.cpp", "mlx-swift", "core-ai-ane"):
            self.assertEqual(rc.read(record(runtime=arm, task=task)).prompt, "random tokens")

    def test_a_weekly_mac_file_fills_a_missing_checksum_and_reports_a_disagreement(self):
        path = self.home / "speeds.jsonl"
        ran = record(runtime="mlx-swift", file="")
        sha = "b" * 64
        line = dict(runtime="mlx-swift", model_id="org/model", repo="org/model", revision=COMMIT, file="", sha256=sha, bytes=123)
        session = dict(schema="cloud-week-session.v1", device="this-mac", jobs=[{"model_files": [line, {"sha256": sha}, None]}])
        self.assertIsNone(rc.model_sha256(ran, path))
        (self.home / "SESSION.json").write_text(json.dumps(session))
        self.assertEqual(rc.model_sha256(ran, path), sha)
        self.assertEqual(rc.read(ran, path).sha256, sha)
        self.assertEqual(rc.read(ran, path).why["file"], "SESSION.json")
        self.assertIsNone(rc.model_sha256(dict(ran, runtime="llama.cpp"), path))
        self.assertIsNone(rc.model_sha256(dict(ran, modelRevision="d" * 40), path))
        other = dict(line, runtime="litert-lm", file="model.litertlm")
        (self.home / "SESSION.json").write_text(json.dumps(dict(session, jobs=[{"model_files": [line, other]}])))
        os.utime(self.home / "SESSION.json", ns=(1, 1))
        self.assertEqual(rc.model_sha256(record(), path), sha)
        self.assertIsNone(rc.model_sha256(record(file="model_int8.litertlm"), path))
        ran["model"]["sha256"] = own = "c" * 64
        with self.assertLogs("record_conditions", level="WARNING") as logged:
            self.assertEqual(rc.model_sha256(ran, path), own)
        self.assertIn(f"recorded model sha256 {own}; SESSION.json checked {sha}", logged.output[0])
        self.assertIsNone(rc.mac_model_file(ran, self.home))

    def cached(self, name, data, repo="org/model"):
        """A file as the Hub cache holds it: a link in the commit's snapshot to a blob named by its sha256."""
        sha = hashlib.sha256(data).hexdigest()
        top = Path(measured_files.repo_dir(repo))
        for folder in (top / "blobs", top / "snapshots" / COMMIT):
            folder.mkdir(parents=True, exist_ok=True)
        (top / "blobs" / sha).write_bytes(data)
        (top / "snapshots" / COMMIT / name).symlink_to(top / "blobs" / sha)
        return sha


class New(Folders):
    def launch(self, rows, **env):
        output = self.home / "launch.jsonl"
        output.write_text("".join(json.dumps(r) + "\n" for r in rows))
        with mock.patch.dict(os.environ, env):
            self.assertEqual(rc.main(["launch", str(output)]), 0)
        return [json.loads(line) for line in output.read_text().splitlines()]

    def test_each_program_keeps_every_field(self):
        rows = [dict(runtime=arm, engineVersion="0.33.1", metrics={"a": [1, 2]}, device={"chip": "M4"})
                for arm in ("mlx-lm", "uzu", "mlx-vlm")]
        rows[-1]["unit"] = "0123456789"
        self.assertEqual(self.launch(rows, BENCH_UNIT="abcdef1234"), [dict({"unit": "abcdef1234"}, **r) for r in rows])

    def test_a_reply_with_a_line_end_of_unicode_stays_one_line(self):
        row = dict(runtime="litert-lm-npu", outputSample="a\u2028b", metrics={})
        self.assertEqual(self.launch([row], BENCH_UNIT="abcdef1234"), [dict(row, unit="abcdef1234")])

    def test_a_line_with_nothing_to_add_keeps_its_bytes(self):
        output, raw = self.home / "launch.jsonl", b'{"runtime":"mlx-lm", "metrics": {"a": 1.50}, "outputSample": "\xe6\x97\xa5"}  \r\n'
        for unit, want in (("", raw), ("abcdef1234", b'{"runtime": "mlx-lm", "metrics": {"a": 1.5}, "outputSample": "\xe6\x97\xa5", "unit": "abcdef1234"}  \r\n')):
            output.write_bytes(raw)
            with mock.patch.dict(os.environ, BENCH_UNIT=unit):
                self.assertEqual(rc.main(["launch", str(output)]), 0)
            self.assertEqual(output.read_bytes(), want)

    def test_compare_dates_only_a_program_that_is_no_release(self):
        import compare
        import mac_program

        path = self.home / "yardstick"
        path.touch()
        os.utime(path, (1704110400, 1704110400))     # noon of 2024-01-01, UTC
        for source in ("own build", "YS_BIN"):
            for released, days in ((False, ["2024-01-01", None, None]), (True, [None] * 3)):
                with mock.patch.object(mac_program, "find", return_value=mac_program.Program(path, None, source)), \
                        mock.patch.object(mac_program, "released", return_value=released):
                    cmd = compare.run_command("compare", self.home, self.home, self.home)
                self.assertFalse([word for word in cmd if word.startswith("BENCH_OWN") and str(self.home) in word])
                env = dict(word.split("=", 1) for word in cmd if word.startswith("BENCH_OWN"))
                rows = [dict(record(), engineVersion=v) for v in ("main-abc", "v0.21.0", "onnxruntime-genai 0.17.1 (release ios xcframework)")]
                self.assertEqual([r.get("release_day") for r in self.launch(rows, **env)], days)

    def test_a_day_in_the_version(self):
        rows = [dict(runtime=arm, engineVersion=version) for arm, version in
                (("uzu", "head-2026-11-03"), ("uzu", "head-abcd"), ("uzu", "head-2026-22-99"), ("mlx-lm", "0.33.1"), ("llama.cpp", "b13368-snapdragon"))]
        self.assertEqual(self.launch(rows, BENCH_UNIT="", BENCH_OWN_PROGRAM_DAY="2024-01-01"), [dict(rows[0], release_day="2026-11-03"), *rows[1:]])

    def test_the_day_in_a_build_note(self):
        for version, note, day in (("main-abc", "bazel source build, 2026-10-27; commit abc", "2026-10-27"),
                                   ("main-abc", "at abc (2026-11-20T11:24:01-08:00), 2026-11-21 05:52-05:54 JST", "2026-11-21"),     # the commit's time first
                                   ("main-abc", "its 26eddcb5 (2026-10-12) raises the count; built 2026-10-20 21:11:51 JST", "2026-10-20"),
                                   ("public-0.19.0", "objects 2026-10-29T01:42-01:43Z, fetched 2026-11-04", "2026-10-29"),
                                   ("main-abc", "NDK 29.0.13113456", None), ("main-abc", None, None), (None, "on 2026-10-27", "2026-10-27"),
                                   ("v0.21.0", "on 2026-10-27", None), ("b13368-snapdragon", "on 2026-10-27", None),
                                   ("onnxruntime-genai 0.17.0 (release aar) + onnxruntime-android 1.30.0 (Maven)", "benchmark built 2026-10-07", None)):
            self.assertEqual(rc.build_day(version, note), day, (version, note))

    def test_external_core_ai_trials(self):
        source = self.home / "raw.json"
        source.write_text(json.dumps({"trials": [{}, {}]}))
        subprocess.run([sys.executable, str(ROOT / "scripts/import_coreai_llm_benchmark.py"), str(source),
                        "--model-id", "model", "--task", "native-benchmark-1024x256", "--engine-version", "head-2026-10-30",
                        "--out-dir", str(self.home)], env=dict(os.environ, BENCH_UNIT="123abc456d", PATH=""),
                        capture_output=True, check=True)
        trials = [json.loads(p.read_text()) for p in self.home.glob("*_trial*.json")]
        self.assertEqual([(r.get("unit"), r.get("release_day")) for r in trials], [("123abc456d", "2026-10-30")] * 2)

    def test_native_import_uses_a_mac_build_day_only_on_the_mac(self):
        path = self.home / "native.json"
        row = dict(runtime="core-ai-ane", engineVersion="head-2026-11-02", unit="abcdef0123")
        path.write_text(json.dumps(row))
        rc.main(["folder", str(self.home)])
        self.assertEqual(json.loads(path.read_text()), row)
        rc.main(["folder", str(self.home), "--mac"])
        self.assertEqual(json.loads(path.read_text()), dict(row, release_day="2026-11-02"))

    def test_a_mac_launch(self):
        sha, output = self.cached("model.litertlm", b"weights"), self.home / "cell.jsonl"
        before = json.dumps(record(cold=True)) + "\n"
        cut = '{"runtime": "litert-lm-cpu", "ta'
        output.write_text(before + "".join(json.dumps(record("litert-lm-cpu", i == 0)) + "\n" for i in range(3)) + cut)
        self.assertEqual(rc.main(["launch", str(output), "--offset", str(len(before)), "--runs", "4"]), 0)
        text = output.read_text()
        self.assertTrue(text.startswith(before) and text.endswith("\n" + cut))   # nothing else is touched
        new = [json.loads(line) for line in text[len(before):].splitlines()[:-1]]
        self.assertEqual([r["conditions"] for r in new], [{"run": i, "runs": 4, "threads": "engine default"} for i in (1, 2, 3)])
        self.assertEqual({(r["model"]["sha256"], r["provenance"]["modelShaSource"]) for r in new}, {(sha, "host")})
        self.assertEqual([rc.missing(r) for r in new], [[]] * 3)

    def test_a_launch_says_where_its_helper_model_is(self):
        folder = {n: self.cached(n, n.encode(), "org/helper") for n in ("config.json", "model.safetensors")}
        sha, commit, output = rc.model_bits.content_key(folder), "b" * 40, self.home / "cell.jsonl"
        staged = self.home / "models/mlx-swift/org__helper"
        staged.parent.mkdir(parents=True)
        staged.symlink_to(Path(measured_files.repo_dir("org/helper")) / "snapshots" / COMMIT)
        did = {"guessedTokens": 90, "acceptedTokens": 45, "acceptedPct": 50.0, "tokensPerRound": 2.5}
        table = self.home / "drafters.json"

        def named(runtime, helper, registered=sha, **more):
            entry = {"where": "beside", "revision": commit, "sha256": registered, **more}
            table.write_text(json.dumps({"mlx-swift": {"org/model": {"org/helper": {k: v for k, v in entry.items() if v}}}}))
            output.write_text(json.dumps(record(runtime, repo="org/model", drafter=helper)) + "\n")
            with mock.patch.dict(os.environ, {"BENCH_WEEK_MAC_DRAFTER_TABLE": str(table)}):
                self.assertEqual(rc.main(["launch", str(output)]), 0)
            return json.loads(output.read_text())["conditions"].get("drafter")

        beside = {**did, "repo": "org/helper", "where": "beside"}
        self.assertEqual(named("litert-lm-drafter-on", did), {**did, "where": "inside"})
        self.assertEqual(named("mlx-swift-drafter-on", {**did, "repo": "org/helper"}), {**beside, "sha256": sha, "revision": commit})
        self.assertEqual(named("mlx-swift-drafter-on", {**did, "repo": "org/helper", "revision": "d" * 40}), {**beside, "sha256": sha, "revision": commit})
        self.assertEqual(named("mlx-swift-drafter-on", {**did, "repo": "org/helper"}, "c" * 64), {**beside, "sha256": sha})
        self.assertEqual(named("mlx-swift-drafter-on", {**did, "repo": "org/helper"}, revision=None), {**beside, "sha256": sha})
        # the registered commit holds another content: the folder was changed after the download
        self.assertEqual(named("mlx-swift-drafter-on", {**did, "repo": "org/helper", "revision": commit}, "c" * 64), {**beside, "sha256": sha})
        self.assertEqual(named("llama.cpp-drafter-on", {**did, "file": "h.gguf"}), {**did, "file": "h.gguf", "where": "beside"})
        with mock.patch.object(measured_files, "at_commit", return_value="e" * 64):      # what a commit holds does not say what ran here
            self.assertEqual(named("mlx-swift-drafter-on", {**did, "repo": "org/not-here", "revision": "d" * 40}),
                             {**beside, "repo": "org/not-here", "revision": "d" * 40})
        self.assertIsNone(named("mlx-swift-drafter-off", None))

    def test_iphone_helper_records(self):
        import build_summary
        import held_rows
        folder = self.home / "device-jsonl"
        folder.mkdir()
        files = {n: self.cached(n, n.encode(), "org/helper") for n in ("config.json", "model.safetensors")}
        sha = rc.model_bits.content_key(files)
        table = self.home / "drafters.json"
        known = dict(where="beside", revision="b" * 40, sha256="c" * 64)
        table.write_text(json.dumps({"mlx-swift": {"org/model": {"org/helper": known}}}))
        counts = dict(guessedTokens=90, acceptedTokens=45, acceptedPct=50.0, tokensPerRound=2.5)
        plain = record(cold=True)
        plain["model"]["sha256"] = "e" * 64
        ordinary = folder / "litert-lm_org_model_short-chat_2026-12-30T00-00-00.000Z.json"
        ordinary.write_text(json.dumps(plain))
        rc.fill_folder(folder)
        before = ordinary.read_bytes()
        for rt, mode, helper, expected in (
                ("litert-lm", "off", None, None), ("litert-lm", "adaptive", counts, dict(counts, where="inside")),
                ("mlx-swift", "off", None, None),
                ("mlx-swift", "on", dict(counts, repo="org/helper", revision=COMMIT),
                 dict(counts, repo="org/helper", revision=COMMIT, where="beside", sha256=sha))):
            arm = rt + "-drafter-" + mode
            run = record(arm, cold=True, speculativeDecoding=mode != "off", sampler="greedy")
            run["device"].update(systemName="iOS", modelIdentifier="iPhone17,1")
            if helper:
                run["conditions"]["drafter"] = helper
            path = folder / f"{arm}_org_model_short-chat_2026-12-30T00-00-00.000Z.json"
            path.write_text(json.dumps(run))
            with mock.patch.dict(os.environ, {"BENCH_WEEK_MAC_DRAFTER_TABLE": str(table)}), mock.patch.object(rc, "here", side_effect=AssertionError):
                rc.main(["folder", str(folder)])
            got = json.loads(path.read_text())
            self.assertEqual(build_summary.record_arm(got), arm)
            self.assertEqual(got["conditions"].get("drafter"), expected)
            self.assertEqual(got["conditions"]["speculativeDecoding"], mode != "off")
            self.assertEqual(got["conditions"]["run"], 1)
            line = f"GATE_FAIL {rt} org/model short-chat drafter={mode}"
            self.assertEqual(held_rows.named_row(line)[0], arm)
            recs = [(str(p), json.loads(p.read_text())) for p in folder.iterdir()]
            self.assertEqual(session_check.Check.row_records(line, recs), [(str(path), got)])
        self.assertEqual(ordinary.read_bytes(), before)
        for rev in (None, known["revision"], "d" * 40):
            helper = dict(counts, repo="org/helper")
            if rev:
                helper["revision"] = rev
            run["conditions"]["drafter"] = helper
            path.write_text(json.dumps(run))
            with mock.patch.dict(os.environ, {"BENCH_WEEK_MAC_DRAFTER_TABLE": str(table)}):
                rc.fill_folder(folder)
            got = json.loads(path.read_text())["conditions"]["drafter"]
            self.assertEqual(got, dict(helper, where="beside", **({"sha256": known["sha256"]} if rev == known["revision"] else {})))

    def test_the_mac_runner_adds_them(self):
        """bench_matrix_mac.sh with a stand-in for the program: its records come out with every condition."""
        sha, program, cells = self.cached("model.litertlm", b"weights"), self.home / "yardstick", self.home / "test.cells"
        lines = "".join(json.dumps(record(cold=i == 0)) + "\n" for i in range(3))
        program.write_text(f"#!{sys.executable}\nimport sys\nif 'run' in sys.argv:\n"
                           f"    open(sys.argv[sys.argv.index('--output') + 1], 'a').write({lines!r})\n")
        program.chmod(0o755)
        cells.write_text("mac litert-lm org/model short-chat runs=3 cooldown=0 context-tokens=2048\n")
        ps = self.home / "bin/ps"       # the runner waits while a conversion runs, and this computer may have one
        ps.parent.mkdir()
        ps.write_text("#!/bin/sh\ncase \"$*\" in *pcpu*) echo '0.0 1 0 init' ;; *) echo 'S init' ;; esac\n")
        ps.chmod(0o755)
        (ps.parent / "ioreg").write_text("#!/bin/sh\n")      # nor does another program's GPU work count
        (ps.parent / "ioreg").chmod(0o755)
        for folder in ("scripts", "android", "models"):    # so that the runner's results go into this folder
            (self.home / "repo").mkdir(exist_ok=True)
            (self.home / "repo" / folder).symlink_to(ROOT / folder)
        run = subprocess.run(["bash", str(self.home / "repo/scripts/bench_matrix_mac.sh"), "run", str(cells)], capture_output=True, text=True,
                             timeout=120, env={**os.environ, "HOME": str(self.home), "YS_BIN": str(program), "CAMPAIGN": "test", "BASE_COOLDOWN": "0",
                                               "BENCH_LEG_MARK": "0", "GATE_RETRY": "0", "PATH": f"{ps.parent}:{os.environ['PATH']}"})
        found = [json.loads(line) for path in self.home.glob("repo/results/raw/test/*.jsonl") for line in path.read_text().splitlines()]
        self.assertEqual([(r["conditions"]["run"], r["conditions"]["runs"], r["model"]["sha256"]) for r in found],
                         [(1, 3, sha), (2, 3, sha), (3, 3, sha)], run.stdout + run.stderr)
        self.assertEqual([(rc.new_form(r), rc.missing(r)) for r in found], [(True, [])] * 3)
        here = rc.which_unit.this_computer() if sys.platform.startswith("linux") else None      # on a Mac the ioreg above says nothing
        self.assertEqual({r.get("unit") for r in found}, {here})

    def test_the_folder_the_program_reads_first(self):
        self.cached("model.litertlm", b"in the cache")
        staged = self.home / "models/litert-lm/org__model/model.litertlm"
        staged.parent.mkdir(parents=True)
        staged.write_bytes(b"put there by hand")
        self.assertEqual(rc.here(record()), (hashlib.sha256(b"put there by hand").hexdigest(), "host"))

    def test_a_file_in_shards_and_a_folder_are_one_hash_of_their_files(self):
        shards = {f"m-0000{i}-of-00002.gguf": self.cached(f"m-0000{i}-of-00002.gguf", b"%d" % i) for i in (1, 2)}
        sha, _ = rc.here(record("llama.cpp", file="m-00001-of-00002.gguf"))
        self.assertEqual(sha, rc.model_bits.content_key(shards))
        folder = {n: self.cached(n, n.encode(), "org/mlx") for n in ("config.json", "model.safetensors")}
        self.assertEqual(rc.here(record("mlx-swift", repo="org/mlx", file="")), (rc.model_bits.content_key(folder), "host"))
        (Path(measured_files.repo_dir("org/model")) / "snapshots" / COMMIT / "m-00002-of-00002.gguf").unlink()
        self.assertEqual(rc.here(record("llama.cpp", file="m-00001-of-00002.gguf"))[0], None)

    def test_an_iphone_sitting(self):
        folder = self.home / "device-jsonl"
        folder.mkdir()
        sha = self.cached("model.gguf", b"gguf")
        cells = {"a": record("llama.cpp-cpu", True, file="model.gguf", at="2026-12-30T00:00:01Z"),
                 "b": record("llama.cpp-cpu", file="model.gguf", at="2026-12-30T00:00:09Z"),
                 "lone": record("llama.cpp-cpu", file="model.gguf", task="long-context-1024-gen256"),
                 "other": {"runtime": "litert-lm", "task": "asr", "metrics": {}}}
        for name, r in cells.items():
            r.setdefault("device", {})["processorCount"] = 6
            (folder / f"{name}.json").write_text(json.dumps(r))
        with mock.patch.dict(os.environ, BENCH_UNIT="abcd001122"), mock.patch.object(rc, "ask_hub", side_effect=AssertionError("the cache has it")):
            self.assertEqual(rc.main(["folder", str(folder)]), 0)
        a, b, lone, other = (json.loads((folder / f"{n}.json").read_text()) for n in cells)
        self.assertEqual([r["conditions"] for r in (a, b)], [{"run": n, "threads": 4, "threadsChosenBy": "bench"} for n in (1, 2)])
        self.assertEqual((a["model"]["sha256"], a["provenance"]), (sha, {"runnerForm": 2, "modelShaSource": "commit"}))
        self.assertEqual(rc.missing(lone), ["which run of its process it is (conditions.run)"])   # its first run is not here
        self.assertEqual(other, dict(cells["other"], unit="abcd001122"))
        self.assertEqual({r["unit"] for r in (a, b, lone)}, {"abcd001122"})
        stamp = (folder / "a.json").stat().st_mtime_ns
        rc.fill_folder(folder)
        self.assertEqual((folder / "a.json").stat().st_mtime_ns, stamp)   # a second pull changes nothing

    def test_a_late_pull_renumbers_only_inferred_runs(self):
        for name in ("a", "c", "d", "b"):
            r = record("mlx-swift", cold=name == "a", file="", at=name)
            if name == "d":
                r["conditions"] = {"run": 7}
            (self.home / f"{name}.json").write_text(json.dumps(r))
            rc.fill_folder(self.home)
        rc.fill_folder(self.home)
        rows = [json.loads(p.read_text()) for p in sorted(self.home.glob("*.json"))]
        self.assertEqual([r["conditions"]["run"] for r in rows], [1, 2, 3, 7])

    def test_the_hub_is_asked_for_a_file_no_list_and_no_cache_has(self):
        with mock.patch.object(rc, "ask_hub", return_value="b" * 64) as ask:
            self.assertEqual(rc.on_the_hub(record()), ("b" * 64, "commit"))
        ask.assert_called_once_with("org/model", "model.litertlm", COMMIT)

    def test_clock_windows(self):
        row = dict(stamps=["2026-10-windows-cli-v1+five-pass"], ttft_clock="", ttft_ends=None,
                   wall_reply=None, reply_converted=False, has_reply_rate=True)
        for platform in ("windows", "android"):
            native = "native-benchmark-1024x256"
            clock = rc.clock_words(platform, native, "llama.cpp-gpu", "llama.cpp", "prefill_tps", row)
            self.assertEqual((clock["owner"], clock["stop"]), ("llama-bench", "scores ready before the first pick"))
            server = rc.clock_words(platform, "short-chat", "llama.cpp", "llama.cpp", "ttft_ms", row)
            self.assertIn("prompt_ms", server["conversion"])
            self.assertEqual(server["owner"], "llama-server")
            reply = rc.clock_words(platform, native, "litert-lm-gpu", "LiteRT-LM", "decode_tps", row)
            self.assertIn("includes the first step", reply["conversion"])
        for converted, start in ((True, "first streamed text"), (False, "before the first output token")):
            reply = rc.clock_words("ios", "short-chat", "litert-lm", "LiteRT-LM", "decode_tps",
                                   dict(row, wall_reply=20, reply_converted=converted))
            self.assertEqual(reply["start"], start)

    def test_the_threads_are_those_of_the_program(self):
        """The two rules of record_conditions.threads, held to the lines of the program they repeat."""
        runtimes = ROOT / "ios/BenchmarkApp/Sources/Runtimes"
        rule = re.search(r"let nThreads = (.+)", (runtimes / "LlamaCppRuntime.swift").read_text())[1]
        self.assertEqual(rule, "max(1, min(8, ProcessInfo.processInfo.processorCount - 2))")
        self.assertEqual([rc.llama_threads(n) for n in (2, 6, 10, 16)], [1, 4, 8, 8])
        self.assertEqual(set(re.findall(r"\.cpu\(.*?\)", (runtimes / "MediaPipeRuntime.swift").read_text())), {".cpu()"})


class Threads(unittest.TestCase):
    """The number of CPU threads in a new record, and who chose it."""

    def app(self, runtime, version, cores=None):
        r = record(runtime)
        r["engineVersion"] = version
        if cores:
            r["device"] = {**(r.get("device") or {}), "processorCount": cores}
        conditions = rc.fill(r, run=1).get("conditions") or {}
        return conditions.get("threads"), conditions.get("threadsChosenBy")

    def test_the_apps_records(self):
        self.assertEqual(self.app("litert-lm-cpu", "v0.21.0"), (4, "engine"))
        self.assertEqual(self.app("litert-lm-cpu", "v0.99.0"), ("engine default", None))    # a version nobody has read
        self.assertEqual(self.app("llama.cpp-cpu", "b13642", cores=6), (4, "bench"))
        self.assertEqual(rc.threads(record("litert-lm-cpu")), ("engine default", "the program sets no number"))  # older: as before

    def test_ort_thread_count_leaves_the_label_in_place(self):
        r = record("onnxruntime-genai", threads="engine default", intraOpThreads=2)
        self.assertEqual(rc.threads(rc.fill(r)), (2, "the record"))
        self.assertEqual(r["conditions"]["threads"], "engine default")

    def test_the_phone_runners_launches(self):
        sys.path.insert(0, os.path.join(rc.measured_files.ROOT, "android", "bench"))
        import run_cell
        said = run_cell.cpu_thread_conditions
        for other in ("vision_executor_settings: backend: CPU", "] Running single-turn conversation\nexecutor_settings: backend: CPU"):
            log = other + "\nbackend_config:\nnumber_of_threads: 97\n"
            self.assertEqual(said("litert-lm", ["tool"], log, "v0.21.0", 8, None, None)["threads"], 4)
        dump = "executor_settings: backend: CPU\nbackend_config:\nnumber_of_threads: 4\n"
        for want, args in (
                ((4, "engine"), ("litert-lm", ["x --backend=cpu"], dump, "v9", 8, None, None)),
                ((4, "engine"), ("litert-lm", ["x --backend=cpu"], "", "v0.21.0", 8, None, None)),
                (None, ("litert-lm", ["x --backend=cpu"], "", "v9", 8, None, None)),
                ((6, "bench"), ("llama.cpp", ["./llama-cli -m f -t 6 -c 2048 --temp 0"], "", "b1", 8, None, None)),
                (None, ("llama.cpp", ["./llama-bench -m f -t 4", "./llama-bench -m f -t 6"], "", "b1", 8, None, None)),
                ((4, "engine"), ("executorch", ["sh -c 'exec ./llama_main --model_path=f'"], "", "v1", 8, None, 4)),
                ((4, "engine"), ("onnxruntime-genai", ["ortgenai_run -i f"], "", "v", 8, None, None)),
                ((16, "engine"), ("onnxruntime-genai", ["ortgenai_run -i f"], "", "v", 64, None, None)),
                ((2, "model"), ("onnxruntime-genai", ["ortgenai_run -i f"], "", "v", 8, 2, None))):
            got = said(*args)
            self.assertEqual((got.get("threads"), got.get("threadsChosenBy")) if got else None, want, args)


class Notes(unittest.TestCase):
    def findings(self, *records):
        check = mock.Mock(spec=session_check.Check, found=[], said=[])
        check.add.side_effect = lambda *words: check.found.append(words)
        check.note.side_effect = check.said.append
        session_check.Check.check_cell_conditions(check, "cell", [("r.json", r) for r in records])
        self.said = check.said
        return check.found

    def test_missing_conditions_are_notes_for_every_form(self):
        whole = record("litert-lm-cpu", run=2, threads="engine default")
        whole["model"]["sha256"], whole["provenance"] = "b" * 64, {"runnerForm": 2}
        self.assertEqual((self.findings(whole), self.said), ([], []))
        for what, part, key in (("which run", "conditions", "run"), ("threads", "conditions", "threads"),
                                ("sha256", "model", "sha256"), ("context", "metrics", "contextTokensConfigured")):
            less = json.loads(json.dumps(whole))
            del less[part][key]
            for version in (1, 2, 3, "2", None):
                less["provenance"]["runnerForm"] = version
                self.assertEqual(self.findings(whole, less), [])
                note, = self.said
                self.assertIn("conditions: cell: 1 of 2 records do not say", note)
                self.assertIn(what, note)
                self.assertEqual("older form" in note, version in (1, None))
        self.assertEqual((self.findings({**record("litert-lm", task="energy"), "provenance": {"runnerForm": 2}}), self.said), ([], []))

    def test_every_runner_marks_its_records(self):
        self.assertTrue(rc.new_form(rc.fill(record())))
        self.assertFalse(rc.new_form(record()))

    def test_only_a_core_ai_bundle_can_declare_no_hash(self):
        r = record(run=2)
        r["provenance"] = {"runnerForm": "2", "modelShaSource": "none"}
        self.assertTrue(rc.new_form(r))
        self.assertEqual(self.findings(r), [])
        self.assertIn("model.sha256", self.said[0])
        self.assertFalse(rc.no_hash(r))

    def test_what_is_not_asked(self):
        self.assertEqual(rc.missing(record("mlx-swift", file="", run=2)), [])   # its commit names the whole folder
        self.assertEqual(rc.missing(record(repo="local/mine", run=2)), [])      # nobody else has the file


class BundleOnThePhone(unittest.TestCase):
    """A stand-in for devicectl whose phone is a folder."""
    ID, FOLDER = "core-ai/qwen3-0.6b-stock-ctx2048", "Documents/CoreAIModels/stock_qwen3_0_6b_ctx2048"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        (self.home / "xcrun").write_text(f"""#!{sys.executable}
import json, os, shutil, sys
a, phone = sys.argv, {str(self.home / 'phone')!r} + "/"
if "info" in a:
    found = os.listdir(phone + a[a.index("--subdirectory") + 1])
    json.dump({{"result": {{"files": [{{"relativePath": name, "resources": {{"isDirectory": False}}}} for name in found]}}}}, open(a[a.index("-j") + 1], "w"))
elif os.path.exists(phone + "busy") and a[a.index("--source") + 1].endswith("main.hash"):
    sys.exit("ERROR: The connection was interrupted.")
else:
    shutil.copy(phone + a[a.index("--source") + 1], a[a.index("--destination") + 1])
""")
        (self.home / "xcrun").chmod(0o755)
        self.asset = self.home / "phone" / self.FOLDER / "m.aimodel"
        self.asset.mkdir(parents=True)
        (self.asset / "main.mlirb").write_bytes(b"program")
        (self.asset.parent / "metadata.json").write_text('{"assets": {"main": "m.aimodel"}}')
        change = mock.patch.dict(os.environ, {"PATH": f"{self.home}{os.pathsep}{os.environ['PATH']}"})
        change.start()
        self.addCleanup(change.stop)

    def record_of(self, line):
        """A new record of a sitting whose notes have this line."""
        folder = self.home / "sitting/device-jsonl"
        folder.mkdir(parents=True)
        (folder.parent / "session_provenance.txt").write_text(line + "\n")
        new = {**record("core-ai-ane", cold=True), "model": {"id": self.ID, "hfRepoId": ""}}
        (folder / "r.json").write_text(json.dumps(new))
        rc.fill_folder(folder)
        return json.loads((folder / "r.json").read_text())

    def test_its_hash(self):
        (self.asset / "main.hash").write_bytes(bytes.fromhex("c" * 64))
        new = self.record_of(rc.bundle_on_phone(self.ID, "phone", "app"))
        self.assertEqual((new["model"]["sha256"], new["provenance"]["modelShaSource"], rc.missing(new)), ("c" * 64, "bundle", []))

    def test_a_bundle_without_one_is_taken_with_a_note(self):
        new = self.record_of(rc.bundle_on_phone(self.ID, "phone", "app"))
        self.assertEqual((new["model"].get("sha256"), new["provenance"]["modelShaSource"], rc.missing(new)), (None, "none", []))
        refused = Notes()
        self.assertEqual((refused.findings(new), refused.said),
                         ([], ["conditions: cell: 1 of 1 records name no model file: the bundle carries no hash"]))

    def test_a_hash_that_is_there_and_was_not_read_is_no_bundle_without_one(self):
        (self.asset / "main.hash").write_bytes(bytes.fromhex("c" * 64))
        (self.home / "phone/busy").touch()
        with self.assertRaisesRegex(ValueError, "main.hash was not read from the phone: ERROR: The connection"):
            rc.bundle_on_phone(self.ID, "phone", "app")

    def test_an_empty_list_of_files_is_no_answer(self):
        (self.asset / "main.mlirb").unlink()
        with self.assertRaisesRegex(ValueError, "were not listed"):
            rc.bundle_on_phone(self.ID, "phone", "app")

    def test_a_phone_that_does_not_answer_is_no_bundle_without_a_hash(self):
        (self.asset.parent / "metadata.json").unlink()
        with self.assertRaisesRegex(ValueError, "was not read from the phone"):
            rc.bundle_on_phone(self.ID, "phone", "app")
        self.assertEqual(rc.missing(self.record_of("")), ["the sha256 of the model file (model.sha256)"])


class Old(unittest.TestCase):
    def test_commit_identifies_the_whole_split_model(self):
        repo = "ggml-org/Qwen4-35B-A3B-GGUF"
        first = "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"
        old = record("llama.cpp", repo=repo, file=first)
        old["modelRevision"] = "3491e7cd686ae33d406931faf76db98fc6cb9c06"
        bits = json.loads((ROOT / "models/file-bits.json").read_text())
        expected, = [sha for sha, row in bits.items() if row.get("read_from") == f"{repo}/{first}"]
        self.assertEqual(rc.model_file(old).sha256, expected)

    def test_what_the_notes_of_a_session_say_is_there(self):
        data = json.loads(Path(rc.OLD_FILES).read_text())
        sizes = {x["sha256"]: str(x["bytes"]) for x in data["commits"] + [c for n in data["names"] for c in n["contents"]] if x.get("bytes")}
        for e in data["sessions"]:
            name, _, recipe = e["said_in"].partition(" and ")
            notes = ROOT / "results/raw" / e["session"] / name
            if not notes.parent.is_dir():
                self.skipTest("this clone has no raw records")
            if recipe:    # the notes say that the phone's files are those of the recipes, which have the sha256
                self.assertIn("sha256 equal the recipes'", notes.read_text(), e)
                self.assertIn(e["sha256"], (ROOT / "models/executorch-files.json").read_text(), e)
                continue
            said = {"start of its hash": e["sha256"][:12], "size": sizes.get(e["sha256"], "no size")}.get(e["by"], e["sha256"])
            self.assertTrue(any(said in part and Path(e["file"]).stem.split(".")[-1] in part
                                for part in re.split(r"\n(?=\S+ model |\n)", notes.read_text())), e)
        for e in data["commits"]:
            self.assertTrue(measured_files.is_sha256(e["sha256"]) and rc.COMMIT.fullmatch(e["revision"]), e)
            listed = measured_files.content_at(e["repo"], e["file"], e["revision"])    # the lists grow, and may name the same content
            if not re.search(r"-\d+-of-\d+\.gguf$", e["file"]):    # of a split model a list has the sum of its first part, this one that of the whole
                self.assertEqual((listed or e)["sha256"], e["sha256"], e)

    def test_a_record_and_its_session(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "raw", "device-jsonl", "r.json")
            path.parent.mkdir(parents=True)
            Path(folder, "raw", "session_provenance.txt").write_text(
                f"core-ai bundle core-ai/m: /x main=m.aimodel main.hash={'c' * 64} asset_bytes=1\n" * 2)
            read = rc.read({"runtime": "core-ai-ane", "model": {"id": "core-ai/m", "hfRepoId": ""}}, str(path))
            self.assertEqual((read.sha256, read.why["file"]), ("c" * 64, "main.hash in session_provenance.txt"))
            new = {**record("core-ai-ane", cold=True), "model": {"id": "core-ai/m", "hfRepoId": ""}}
            path.write_text(json.dumps(new))
            rc.fill_folder(path.parent)
            new = json.loads(path.read_text())
            self.assertEqual((new["model"]["sha256"], new["provenance"]["modelShaSource"], rc.missing(new)), ("c" * 64, "bundle", []))
            self.assertEqual(rc.threads({"conditions": {"cpuThreadsPolicy": "engine heuristic"}}), ("engine default", "the record"))
            unknown = record("llama.cpp-cpu", file="m.gguf")
            del unknown["modelRevision"], unknown["device"]
            read = rc.read(unknown, str(path))
            self.assertEqual((read.sha256, read.revision, read.threads, read.run), (None,) * 4)   # nothing is guessed


if __name__ == "__main__":
    unittest.main()
