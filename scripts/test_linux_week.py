"""Offline checks of the weekly Linux CPU list: the host's half (run_linux_week.py) and the half that sends it, waits for the
queue and brings it home (linux_week.py), each failure with stand-ins for the engines, the Hub, ssh and the queue."""
import argparse
import contextlib
import csv
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error

import dashboard_job as job
import dashboard_post
import linux_engines as engines
import linux_launch as cpu
import linux_week as home
import run_linux_week as week
import school_maths
import validate_cells
import version_trigger

LIST = engines.ROOT / "matrices/dashboard-linux-v1.cells"
CPU = "Example CPU 8-Core"
QWEN = "linux llama.cpp org/a native-benchmark-1024x256 runs=4 context-tokens=2048 file=a.gguf revision=" + "a" * 40


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Quiet(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.use(patch.object(cpu.cpu_weights, "root", return_value=self.temp / "weights"))
        self.out = io.StringIO()
        for name in ("sys.stdout", "sys.stderr"):
            self.use(patch(name, self.out))

    def use(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value


class ListTest(Quiet):
    def rows(self, *lines):
        path = self.temp / "list.cells"
        path.write_text("\n".join(lines) + "\n")
        return week.read_cells(path)

    def test_the_list(self):
        rows, beside = week.split(week.read_cells(LIST))   # a week's new releases stand beside the pinned rows
        self.assertEqual(len(rows), 23)
        self.assertLessEqual({key[0] for key in beside}, {engines.LITERT, engines.LLAMA})
        for task, llama in ((week.SHORT, 5), (cpu.NATIVE, 8)):   # five models; three of them with a second llama.cpp file at 1,024/256
            self.assertEqual(sorted(row[0] for row in rows if row[2] == task), [engines.LITERT] * 5 + [engines.LLAMA] * llama)
        threads = {arm: {row[3].get("cpu-threads") for row in rows if row[0] == arm} for arm in (engines.LITERT, engines.LLAMA)}
        # Another number of threads, or another limit of other work, is another way of measuring and needs a new word: under the same
        # one, session_pct would hold every later list against the speeds of the old way. None: llama.cpp's own default.
        self.assertEqual((cpu.STAMP, week.OTHERS_LIMIT, threads), ("2026-12-linux-alone-v4+cpu-weight-cache", 0.25, {engines.LITERT: {"6"}, engines.LLAMA: {None}}))
        anchors = [(row[0], row[1], row[2]) for row in rows if row[3].get("anchor")]
        self.assertEqual({a[0] for a in anchors}, {engines.LLAMA, engines.LITERT})
        self.assertEqual({a[2] for a in anchors}, {cpu.NATIVE})
        self.assertEqual(anchors, [(r[0], r[1], r[2]) for r in rows[:2]])   # the first two that run

    def test_only_the_named_rows_of_a_release_with_what_they_are_held_against(self):
        anchor = QWEN.replace("org/a", "org/k") + " anchor=1"
        other = QWEN.replace("llama.cpp", "litert-lm").replace("runs=4", "backend=cpu runs=4")
        rows = self.rows(anchor, anchor + " beside=b2", QWEN, QWEN + " beside=b2", QWEN + " beside=b3", other, QWEN.replace("org/a", "org/b"),
                         QWEN.replace("org/a", "org/b") + " beside=b2")
        found = week.pairs(rows, [f"llama.cpp:org/a:{cpu.NATIVE}:b2"])
        self.assertEqual([(row[1], row[3].get("beside")) for row in found], [("org/k", None), ("org/a", None), ("org/a", "b2")])
        found = week.pairs(rows, [f"llama.cpp:org/a:{cpu.NATIVE}", f"llama.cpp:org/a:{cpu.NATIVE}:b2", f"litert-lm:org/a:{cpu.NATIVE}"])
        self.assertEqual([(row[0], row[1], row[3].get("beside")) for row in found],
                         [("llama.cpp", "org/k", None), ("llama.cpp", "org/a", None), ("llama.cpp", "org/a", "b2"), ("litert-lm", "org/a", None)])
        for names in ([f"llama.cpp:org/a:{cpu.NATIVE}:b4"], [f"litert-lm:org/a:{cpu.NATIVE}"]):     # no list without a row of a new release
            self.assertEqual(week.pairs(rows, names), [])

    def test_a_row_this_arm_cannot_measure_is_refused(self):
        self.assertEqual(len(self.rows(QWEN, "mac mlx-swift org/a short-chat runs=5")), 1)
        for old, new in (("llama.cpp", "mlx-swift"), ("llama.cpp", "litert-lm"), ("runs=4", "runs=5"),
                         ("context-tokens=2048", "context-tokens=4096"), ("a" * 40, "main"), (" file=a.gguf", ""),
                         ("runs=4", "runs=4 cooldown=60"), ("native-benchmark-1024x256", "long-context-1024"),
                         ("runs=4", "runs=4 backend=gpu")):
            with self.subTest(new=new), self.assertRaisesRegex(ValueError, "list.cells:1"):
                self.rows(QWEN.replace(old, new))
        self.assertEqual(len(self.rows("linux litert-lm org/a short-chat backend=cpu runs=4 context-tokens=2048 file=a.litertlm "
                                       "revision=" + "a" * 40)), 1)
        with self.assertRaisesRegex(ValueError, "no linux row"):
            self.rows("# nothing")

    def test_two_rows_never_share_a_launch(self):
        two = [QWEN.replace(" org/a ", f" org/made/{m} ") for m in "ab"]
        self.assertNotEqual(*two)
        self.assertEqual(len(self.rows(*two)), 2)   # one repository, a folder a model
        self.assertEqual(week.on_hub("org/made/a", "a.gguf"), ("org/made", "a/a.gguf"))
        self.assertEqual(week.on_hub("org/a", "a.gguf"), ("org/a", "a.gguf"))
        with self.assertRaisesRegex(ValueError, "two rows would share"):
            self.rows(QWEN, QWEN.replace("file=a.gguf", "file=b.gguf"))

    def test_the_two_releases_take_turns(self):
        pin, new = dict(tag="b1"), dict(tag="b2")
        rows = [("llama.cpp", m, cpu.NATIVE, {}) for m in "abc"] + [("litert-lm", "a", cpu.NATIVE, {})]
        versions = {"llama.cpp": [pin, new], "litert-lm": [dict(tag="v1")]}
        tags = {("llama.cpp", m, cpu.NATIVE): ["b2"] for m in "ac"}   # no row of the new release beside b
        self.assertEqual([(row[1], asset["tag"]) for row, asset in week.order(rows, tags, versions)],
                         [("a", "b1"), ("a", "b2"), ("b", "b1"), ("c", "b2"), ("c", "b1"), ("a", "v1")])

    def test_the_1024_rows_of_all_models_run_before_the_short_chats(self):
        rows = [("llama.cpp", m, task, {}) for m in "ab" for task in (week.SHORT, cpu.NATIVE)]
        tags = {row[:3]: ["b2"] for row in rows}
        found = [(row[2], row[1], asset["tag"]) for row, asset in week.order(rows, tags, {"llama.cpp": [dict(tag="b1"), dict(tag="b2")]})]
        self.assertEqual(found, [(cpu.NATIVE, "a", "b1"), (cpu.NATIVE, "a", "b2"), (cpu.NATIVE, "b", "b2"), (cpu.NATIVE, "b", "b1"),
                                 (week.SHORT, "a", "b1"), (week.SHORT, "a", "b2"), (week.SHORT, "b", "b2"), (week.SHORT, "b", "b1")])

    def test_the_list_checker_knows_the_registered_releases(self):
        line = next(l for l in LIST.read_text().splitlines() if l.startswith("linux llama.cpp") and "anchor" not in l)
        path = self.temp / "list.cells"
        path.write_text(f"{line}\n{line} beside=b99999\n")
        self.assertIn("beside=b99999: llama.cpp b99999 is not in ops/linux-engines.json", " ".join(self.checked(path)))
        with patch.dict(engines.LLAMA_LINUX, {"b99999": dict(url="u")}):
            self.assertEqual(self.checked(path), [])

    def checked(self, path):
        return [str(e) for e in validate_cells.validate_file(str(path))[0]]

    def test_only_a_registered_release_runs_beside_the_pin(self):
        pinned = engines.releases()[engines.LLAMA]["tag"]
        rows = self.rows(QWEN, QWEN + " beside=b99999", QWEN + " beside=b99998", QWEN + f" beside={pinned}")
        plain, tags = week.split(rows)
        self.assertEqual((len(plain), tags), (1, {rows[0][:3]: ["b99999", "b99998", pinned]}))
        with patch.dict(engines.LLAMA_LINUX, {"b99999": dict(url="u")}):
            files, broken = week.engine_files(tags)
        self.assertEqual([a["tag"] for a in files[engines.LLAMA]], [pinned, "b99999"])
        self.assertEqual(broken, ["FAIL llama.cpp every cell beside=b99998: llama.cpp b99998 is not in ops/linux-engines.json",
                                  f"FAIL llama.cpp every cell beside={pinned}: llama.cpp {pinned} is the pinned release"])
        with self.assertRaisesRegex(ValueError, "no linux row on the pinned release"):
            self.rows(QWEN + " beside=b99999")

    def test_the_release_step_writes_rows_beside_the_list(self):
        """version_trigger puts a registered release beside every row that runs, the anchors too, and into no other."""
        root = self.temp / "repo"
        (root / "ops/dashboard-v1").mkdir(parents=True)
        (root / "matrices").mkdir()
        (root / "matrices/list.cells").write_text("".join(
            line for line in LIST.read_text().splitlines(keepends=True) if " beside=" not in line))
        (root / "ops/dashboard-v1/schedule.json").write_text(json.dumps(dict(
            cells="matrices/list.cells", anchors="matrices/anchors.cells", devices={})))
        for registry, twins in (({"llama.cpp": {}}, 0), ({"llama.cpp": {"b99999": {}}}, 13)):
            (root / "ops/linux-engines.json").write_text(json.dumps(registry))
            platforms, *_ = version_trigger.queue_twins(root, "llama.cpp", "b99999", "b13368", "2026-12-23", root / "no-logs")
            self.assertEqual((platforms["linux"]["twins"], platforms["linux"]["lines"]), (twins, 13))
        rows = week.read_cells(root / "matrices/list.cells")
        self.assertEqual((len(week.split(rows)[0]), len(week.split(rows)[1])), (23, 13))
        # The next release goes beside the pinned rows as well, never beside the rows of the last one.
        (root / "ops/linux-engines.json").write_text(json.dumps({"llama.cpp": {"b100001": {}}}))
        platforms, *_ = version_trigger.queue_twins(root, "llama.cpp", "b100001", "b13368", "2026-12-30", root / "no-logs")
        self.assertEqual(platforms["linux"]["twins"], 13)
        found = week.split(week.read_cells(root / "matrices/list.cells"))[1]
        self.assertEqual({tuple(tags) for tags in found.values()}, {("b100001", "b99999")})

    def test_a_release_is_registered_with_its_publishers_digest(self):
        registry = self.temp / "linux-engines.json"
        registry.write_text(json.dumps({"llama.cpp": {}, "litert-lm": {}}))
        name = "llama-b7-bin-ubuntu-x64.tar.gz"
        asset = dict(name=name, size=7, browser_download_url="https://x/" + name, digest="sha256:" + "c" * 64)
        with patch.object(engines, "read_json", return_value={"assets": [asset, dict(asset, name="other")]}):
            self.assertTrue(engines.register("llama.cpp", "b7", registry))
            self.assertFalse(engines.register("llama.cpp", "b7", registry))
        saved = registry.read_text()
        self.assertEqual(json.loads(saved)["llama.cpp"]["b7"]["artifact_sha256"], "c" * 64)
        for bad in (dict(asset, digest="sha256:" + "d" * 64), dict(asset, digest=None)):
            with patch.object(engines, "read_json", return_value={"assets": [bad]}), self.assertRaises(ValueError):
                engines.register("llama.cpp", "b7", registry)
        wheel = dict(filename="litert_lm_api-1.2.3-cp311-manylinux_2_28_x86_64.whl", url="https://y/w.whl", size=8,
                     digests=dict(sha256="e" * 64))
        with patch.object(engines, "read_json", return_value={"urls": [dict(wheel, filename="a-macosx.whl"), wheel]}):
            self.assertTrue(engines.register("litert-lm", "v1.2.3", registry))


class FetchTest(Quiet):
    DATA = b"model file bytes" * 100

    def setUp(self):
        super().setUp()
        self.use(patch.object(week, "MODELS", self.temp / "models"))
        self.use(patch.object(week.time, "sleep"))
        self.opts = dict(file="a.gguf", revision="a" * 40)
        self.listing = {"a.gguf": dict(size=len(self.DATA), sha256=sha(self.DATA)), "b.gguf": dict(size=1, sha256=None)}
        self.use(patch.object(week.model_bits, "hub_files", lambda model, revision: (revision, self.listing)))
        self.path = week.model_path("org/a", self.opts)

    def answers(self, *parts):
        """The Hub's answers in turn: bytes (cut where they end) or an error."""
        turn = iter(parts)
        self.asked = []

        def urlopen(request, timeout):
            self.asked.append(request.headers.get("Range"))
            part = next(turn)
            if isinstance(part, Exception):
                raise part
            source = io.BytesIO(part[1])
            source.status = part[0]
            return source
        return patch.object(week.urllib.request, "urlopen", urlopen)

    def test_a_cut_download_goes_on_where_it_stopped(self):
        with self.answers((200, self.DATA[:500]), urllib.error.URLError("down"), (206, self.DATA[500:])):
            week.fetch("org/a", self.opts)
        self.assertEqual(self.asked, [None, "bytes=500-", "bytes=500-"])
        self.assertEqual(self.path.read_bytes(), self.DATA)
        self.assertEqual(week.words_of(week.note_of(self.path)), sha(self.DATA))
        with self.answers():
            week.fetch("org/a", self.opts)   # here already: nothing is asked

    def test_a_cut_checksum_is_written_again(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(self.DATA)
        note = week.note_of(self.path)
        for cut in (b"", sha(self.DATA)[:20].encode()):
            note.write_bytes(cut)
            with self.answers():
                week.fetch("org/a", self.opts)
            self.assertEqual(week.words_of(note), sha(self.DATA))

    def test_a_wrong_file_never_gets_the_name(self):
        wrong = b"x" * len(self.DATA)
        with self.answers(*[(200, wrong)] * week.FETCH_TRIES), self.assertRaisesRegex(ValueError, "checksum"):
            week.fetch("org/a", self.opts)
        self.assertEqual(self.asked, [None] * week.FETCH_TRIES)
        self.assertFalse(self.path.exists())
        with self.assertRaisesRegex(ValueError, "no checksum on the Hub"):
            week.fetch("org/a", dict(self.opts, file="b.gguf"))

    def test_one_missing_file_keeps_the_others(self):
        rows = [("llama.cpp", "org/a", cpu.NATIVE, self.opts), ("llama.cpp", "org/b", cpu.NATIVE, dict(self.opts, file="b.gguf"))]
        pin, new = dict(artifact="pin.tgz"), dict(artifact="new.tgz")
        self.use(patch.object(week, "engine_files", return_value=({"llama.cpp": [pin, new]}, [])))
        for missing, able in ((None, True), (new, True), (pin, False)):
            def download(asset, cache):
                if asset is missing:
                    raise ValueError("release SHA-256 mismatch")
            week.engine_files.return_value[1].clear()   # a list of its own at every call
            with self.subTest(missing=missing), patch.object(engines, "download", download), \
                    self.answers((200, self.DATA)):
                failed, can = week.fetch_all(rows)
                self.assertEqual((can, len(failed)), (able, 1 + (missing is not None)))
        self.path.unlink()
        with patch.object(engines, "download"), self.answers(*[urllib.error.URLError("down")] * 9):
            self.assertFalse(week.fetch_all(rows)[1])


class DisturbedTest(Quiet):
    def test_each_launch_set_aside_keeps_both_files(self):
        launches = iter(range(1, 7))

        def launch(folder, stem):
            number = str(next(launches))
            for suffix in (".log", ".jsonl"):
                (folder / (stem + suffix)).write_text(number)
            return [dict(conditions=dict(notAlone="busy"))]

        with patch.object(cpu, "launch", launch):
            for _ in range(2):
                with self.assertRaises(cpu.Disturbed):
                    cpu.capture_alone(self.temp, "cell")
        for number in range(1, 7):
            for suffix in (".log", ".jsonl"):
                self.assertEqual((self.temp / f"cell{suffix}{cpu.SET_ASIDE}{number}").read_text(), str(number))

    def test_only_the_host_log_names_the_busiest_other_programs(self):
        proc = self.temp / "proc"
        proc.mkdir()
        engine = os.getpid() + 1
        snapshot = cpu.program_ticks

        def ticks():
            # The engine and the runner use more time than any other program.
            for offset, (name, base, change) in enumerate([
                    ("runner", 0, 900), ("engine", 0, 800), ("slow", 900, 1), ("worker", 1, 20),
                    ("worker", 2, 20), ("compiler", 4, 30), ("backup", 5, 10), ("path/bin", 0, 700), ("cmd arg", 0, 600)]):
                pid = os.getpid() + offset
                folder = proc / str(pid)
                folder.mkdir(exist_ok=True)
                total = base + (change if samples.call_count % 2 == 0 else 0)
                fields = ["S", *(["0"] * 10), str(total), *(["0"] * 8)]
                (folder / "stat").write_text(f"{pid} ({name}) " + " ".join(fields))
            return snapshot(proc)

        timings = dict(prompt_n=1024, predicted_n=256, prompt_per_second=100, predicted_per_second=10, prompt_ms=10240)
        samples = self.use(patch.object(cpu, "program_ticks", side_effect=ticks))
        server = self.use(patch.object(cpu, "Popen")).return_value
        server.pid, server.poll.return_value = engine, None
        self.use(patch.object(cpu, "gate", return_value={}))
        self.use(patch.object(cpu, "request", return_value=dict(timings=timings)))
        self.use(patch.object(cpu.Watch, "watch", return_value=None))
        self.use(patch.object(cpu.Watch, "between", return_value=(1, 1)))
        asset = engines.releases()[engines.LLAMA]
        with self.assertRaises(cpu.Disturbed) as error:
            cpu.capture_alone(self.temp, "cell", engines.LLAMA, "llama.cpp", Path("m"), dict(id="org/a"), cpu.NATIVE,
                              dict(cpusAllowedList="0,1", cpuThreads=2, maxOutputTokens=256), {}, None, asset,
                              (Path("llama-server"), asset["tag"]), 1)
        self.assertEqual(samples.call_count, 2 * cpu.LAUNCHES)
        lines = [line for line in self.out.getvalue().splitlines() if "programs" in line]
        self.assertEqual(lines, ["Busiest other programs: worker, compiler, backup"] * cpu.LAUNCHES)
        self.assertNotIn("worker", str(error.exception))
        for path in self.temp.glob("cell.*"):
            self.assertNotIn("worker", path.read_text())


class HostTest(Quiet):
    """measure_week over a stand-in for the launches."""

    def setUp(self):
        super().setUp()
        self.use(patch.object(cpu, "OTHERS_LIMIT", 0.5))   # the list sets its own
        self.use(patch.object(week, "MODELS", self.temp / "models"))
        self.pin, self.new = (dict(tag=t, artifact=t, artifact_sha256=t * 2) for t in ("b1", "b2"))
        self.known = {"b2": self.new}
        self.use(patch.object(engines, "releases", lambda: {"llama.cpp": self.pin, "litert-lm": dict(self.pin, tag="v1")}))
        self.use(patch.object(engines, "beside", self.beside))
        self.use(patch.object(engines, "missing", side_effect=lambda assets: [a for a in assets if a["tag"] in self.absent]))
        self.use(patch.object(engines, "install", side_effect=lambda runtime, asset, room: ("engine", asset["tag"])))
        self.use(patch.object(cpu, "machine", return_value=(
            dict(modelIdentifier=CPU, sockets=1, physicalCores=8, processorCount=16, systemVersion="6.8"),
            dict(cpusAllowedList="0,1", cpuThreads=2))))
        self.use(patch.object(week, "host_facts", lambda device, conditions: dict(cpu=device["modelIdentifier"])))
        self.use(patch.object(week, "private_words", lambda: ["host.example", "192.0.2.7"]))
        self.use(patch.object(cpu, "capture_alone", self.capture))
        self.missing = self.use(patch.object(cpu.cpu_weights, "missing", return_value=False))
        self.absent, self.wrong, self.launched, self.speed, self.told = set(), {}, [], {}, {}
        self.clock, self.minutes, self.hangs = 0.0, lambda path: 0, "none"
        self.cells = self.temp / "list.cells"
        self.write(*("ab"))

    def beside(self, runtime, tag):
        if tag not in self.known:
            raise ValueError(f"{tag} is not registered")
        return self.known[tag]

    def write(self, *models, anchor="a", new="", chats=False):
        lines = []
        for m in models:
            for runtime, more in (("llama.cpp", ""), ("litert-lm", " backend=cpu")):
                lines.append(f"linux {runtime} org/{m} {cpu.NATIVE} runs=4 context-tokens=2048 file={m}.bin "
                             f"revision={'a' * 40}{more}" + (" anchor=1" if m == anchor else ""))
                lines += [f"{lines[-1]} beside={new}"] if new and runtime == "llama.cpp" else []
            path = week.model_path(f"org/{m}", dict(file=f"{m}.bin", revision="a" * 40))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(m.encode())
            week.note_of(path).write_text(sha(m.encode()) + "\n")
        lines += [line.replace(f" {cpu.NATIVE} ", f" {week.SHORT} ").replace(" anchor=1", "") for line in lines if chats]
        self.cells.write_text("\n".join(lines) + "\n")

    def capture(self, folder, stem, runtime, arm, path, model, task, conditions, device, thinking, asset, engine, wait,
                until=float("inf")):
        self.launched.append(stem)
        self.told[stem] = thinking
        if self.hangs in stem:
            self.clock = min(until, self.clock + 3600)   # what ends an engine that does nothing any more
            raise ValueError("the engine was still at work and was ended")
        self.clock += 60 * self.minutes(path) / (3 if task == week.SHORT else 1)
        for part, error in self.wrong.items():
            if part in stem:
                if isinstance(error, list):
                    if not error:
                        continue
                    error = error.pop(0)
                raise error
        speed = self.speed.get(stem, 100.0)
        records = [dict(timestamp="t", metrics=dict(coldRun=i == 0, promptTokensPerSecond=speed, decodeTokensPerSecond=speed / 10, harnessStamp=cpu.STAMP),
                        conditions=dict(othersCores=0.1, othersCoresPrefill=0.1, othersCoresDecode=0.3),
                        provenance=dict(campaign=folder.name)) for i in range(4)]
        (folder / f"{stem}.log").write_text(f"load {Path.home()}/models on host.example at 192.0.2.7\n")
        (folder / f"{stem}.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n")
        return records

    def run_list(self, *more):
        code = week.main([str(self.cells), "--campaign", "camp", "--out", str(self.temp / "out"), "--cpu", CPU, *more])
        self.folder = self.temp / "out/camp"
        read = lambda name: json.loads((self.folder / name).read_text()) if (self.folder / name).exists() else None
        return code, read(week.MANIFEST), read("HOST.json")

    def failures(self):
        path = self.folder / "FAILURES.txt"
        return path.read_text().splitlines() if path.exists() else []

    def test_a_model_is_told_to_think_or_not_as_on_the_other_machines(self):
        """run_cell.THINKING: yes, no, or nothing is said."""
        models = ("qwen3.5-4b", "gemma-4-e2b", "qwen3-4b")
        self.write(*models, anchor=models[0], chats=True)
        self.assertEqual(self.run_list()[0], 0)
        told = lambda runtime: [self.told[week.capture_stem(runtime, f"org/{m}", week.SHORT)] for m in models]
        self.assertEqual(told("llama.cpp"), [True, False, None])
        self.assertEqual(told("litert-lm"), [True, None, None])   # a Gemma 4 file answers at once by itself

    def test_room_and_time_for_each_missing_weight_file(self):
        self.write("a", chats=True)
        rows = week.read_cells(self.cells)
        args = argparse.Namespace(out=self.temp, campaign="camp", minutes=1)
        assets = engines.releases()
        run = week.Week(args, rows, {}, {}, {k: [v] for k, v in assets.items()}, {})
        self.missing.return_value = True
        with patch.object(cpu.cpu_weights, "require_space") as space:
            run.check_files()
            space.assert_called_once_with(1, 1 << 30)
        native, chat = [row for row in rows if row[0] == engines.LITERT]
        run.took = {row[:3]: (10, 1) for row in rows}
        run.deadline = 49
        with patch.object(week.time, "monotonic", return_value=0):
            self.assertFalse(run.fits(native, [native, chat], self.new))  # two builds and three launches
            self.assertTrue(run.fits(native, [native, chat]))           # one build
            self.assertEqual(run.over_at(native, self.new, [native, chat]), 19)
            self.missing.return_value = False
            self.assertTrue(run.fits(native, [native, chat], self.new))
        limits = json.loads((engines.ROOT / "ops/dashboard-v1/schedule.json").read_text())["devices"]["linux-cpu"]
        self.assertGreaterEqual(limits["measure"]["disk_gib"], 19)
        self.assertGreater(limits["measure"]["minutes"], 120)
        self.assertLessEqual(limits["measure"]["minutes"] + limits["release_mornings"]["wait_minutes"], 165)

    def test_build_once_per_file_and_release_before_both_tasks(self):
        cpu.machine.return_value[1]["maxOutputTokens"] = 256
        self.write("a", chats=True)
        self.known["v2.0.0"] = dict(self.new, tag="v2.0.0")
        lines = self.cells.read_text().splitlines()
        self.cells.write_text("\n".join(lines + [line + " beside=v2.0.0" for line in lines if "litert-lm" in line]))
        self.missing.side_effect = lambda directory, model: not cpu.cpu_weights.snapshot(directory)
        built = []

        def package(argv, env, log, wait, cpus, until, task, thinking):
            path = Path(argv[argv.index("--cache-dir") + 1]) / "a.xnnpack_cache"
            built.append(path)
            path.write_bytes(b"weights")
            log.write_text(f"XNNPack weight cache build for '{path}'")
            self.assertEqual(task, cpu.NATIVE)
            return [(dict(promptTokenCount=1024, generatedTokenCount=256, promptTokensPerSecond=99, decodeTokensPerSecond=9),
                     None, {}, i == 0) for i in range(4)]

        with patch.object(cpu, "litert_runs", package):
            code, manifest, host = self.run_list()
        self.assertEqual(code, 0, self.out.getvalue())
        self.assertEqual((code, manifest["cells_with_records"], manifest["new_release_cells"]), (0, 4, 2), self.out.getvalue())
        self.assertEqual(len(set(built)), 2)
        self.assertEqual(len(built), 2)
        first = [json.loads(line) for path in self.folder.glob("*__cache.jsonl") for line in path.read_text().splitlines()]
        self.assertEqual(len(first), 8)
        self.assertTrue(all(r["metrics"]["firstEver"] and r["conditions"]["engineCache"]["xnnpackWeightCache"] == "built" for r in first))

    def test_a_whole_list(self):
        self.speed["llama.cpp_org_a_native-benchmark-1024x256__turn2"] = 98.0
        code, manifest, host = self.run_list()
        self.assertEqual((code, manifest["state"], manifest["cells_expected"], manifest["cells_with_records"]),
                         (0, "complete", 4, 4))
        self.assertEqual(self.failures(), [])
        self.assertEqual((host["othersLimitCores"], cpu.OTHERS_LIMIT), (0.25, 0.25))   # what its gate and its judge take
        self.assertEqual([a["ratio"]["promptTokensPerSecond"] for a in host["anchors"]], [0.98, 1.0])
        # Two launches a row, the second ones in the opposite order; the anchors stand first and close the list.
        self.assertEqual(self.launched, [*self.launched[:4], *(f"{s}__turn2" for s in reversed(self.launched[:4]))])
        self.assertEqual(len([n for n in manifest["files"] if n.endswith(".jsonl")]), 8)
        for name, digest in manifest["files"].items():
            self.assertEqual(week.sha256(self.folder / name), digest)
        self.assertEqual({p.name for p in self.folder.iterdir()}, set(manifest["files"]) | {week.MANIFEST})
        # what was measured and its logs, nothing else: no list, no script, no text to read
        self.assertEqual({Path(name.split(".quarantine")[0]).suffix for name in manifest["files"]} - {".json", ".jsonl", ".log", ".txt"}, set())
        text = "".join(p.read_text() for p in self.folder.iterdir())
        for private in ("host.example", "192.0.2.7", str(Path.home())):
            self.assertNotIn(private, text)
        launched = len(self.launched)
        self.assertEqual((self.run_list()[0], len(self.launched)), (2, launched))   # a closed run stays as it is

    def test_a_folder_for_temporary_files_that_names_a_job_is_not_told(self):
        folder = self.temp / "logs"
        folder.mkdir()
        for temp, told in (("/home/user/jobs/job-7/tmp", "$TMPDIR"), (f"{Path.home()}/job-7/tmp", "$TMPDIR"), ("/tmp", "/tmp")):
            (folder / "a.log").write_text(f"listening on unix://{temp}/x/server.sock, models in {Path.home()}/models\n")
            with patch.object(week.tempfile, "gettempdir", return_value=temp):
                week.scrub(folder)
            self.assertEqual((folder / "a.log").read_text(), f"listening on unix://{told}/x/server.sock, models in ~/models\n")

    def test_restart_replaces_a_disturbed_launch(self):
        # The runner stopped after writing the records and before setting them aside.
        stem = week.capture_stem(engines.LLAMA, "org/b", cpu.NATIVE)
        folder = self.temp / "out/camp"
        folder.mkdir(parents=True)
        records = folder / (stem + ".jsonl")
        records.with_suffix(".log").write_text("first launch")
        saved = [dict(runtime=engines.LLAMA, task=cpu.NATIVE, model=dict(id="org/b"),
                      metrics=dict(harnessStamp=cpu.LLAMA_STAMP, coldRun=i == 0,
                                   promptTokensPerSecond=71, decodeTokensPerSecond=8),
                      conditions={"notAlone": "other work beside the decode"} if i == 2 else {})
                 for i in range(cpu.RUNS)]
        records.write_text("".join(json.dumps(r) + "\n" for r in saved))
        code, manifest, host = self.run_list()
        self.assertEqual((code, manifest["cells_with_records"]), (0, 4))
        self.assertNotIn("notAlone", records.read_text())
        self.assertIn(stem, self.launched)
        self.assertTrue(any("notAlone" in (folder / name).read_text() for name in host["setAside"]))

    def test_the_same_run_again_does_what_is_missing(self):
        """The machine went down in the third launch: its log is there, its records are not."""
        self.wrong = {"llama.cpp_org_b": KeyboardInterrupt()}
        with self.assertRaises(KeyboardInterrupt):
            self.run_list()
        self.folder = self.temp / "out/camp"
        cut = "llama.cpp_org_b_native-benchmark-1024x256.log"
        (self.folder / cut).write_text("half")
        self.assertFalse((self.folder / week.MANIFEST).exists())
        first, self.launched, self.wrong = self.launched, [], {}
        code, manifest, host = self.run_list()
        self.assertEqual((code, manifest["state"], manifest["cells_with_records"], len(host["anchors"])), (0, "complete", 4, 2))
        self.assertEqual(len(first), 3)
        self.assertEqual([s.replace("_native-benchmark-1024x256", "") for s in self.launched],
                         ["llama.cpp_org_b", "litert-lm-cpu_org_b", "litert-lm-cpu_org_b__turn2", "llama.cpp_org_b__turn2",
                          "litert-lm-cpu_org_a__turn2", "llama.cpp_org_a__turn2"])
        self.assertTrue(host["setAside"][0].startswith(cut + week.CUT))
        self.assertIn("load ", (self.folder / cut).read_text())

    def test_a_second_list_on_the_machine_ends_at_once(self):
        """A list or a fetch of another campaign: it says who is at work, and its exit code that the machine is not its to give back."""
        folder = self.temp / "out/camp"
        with week.alone("first"):
            folder.mkdir(parents=True)
            (folder / "at-work.log").write_text("half")   # of a launch that the first list has open
            for more in ((), ("--fetch-only",), ("--rehearsal", "--models", "org/a")):
                with self.subTest(more=more), patch.object(week.os, "sched_setaffinity", create=True), \
                        patch.object(week.os, "sched_getaffinity", return_value={0}, create=True):
                    self.assertEqual(self.run_list(*more)[0], 4)
                    self.assertIn(f"run_linux_week: first (process {os.getpid()}) is at work on this machine", self.out.getvalue())
            self.assertEqual(([p.name for p in folder.iterdir()], self.launched), (["at-work.log"], []))
        self.assertEqual(self.run_list()[0], 0)

    def twice(self, campaign, leaves, *more):
        """The exit code of a list that is started while another start of it is at work; leaves(folder): what that one does until its end."""
        held, folder, self.launched = threading.Event(), self.temp / "out" / campaign, []

        def first():
            with week.alone(campaign):
                held.set()
                end = time.monotonic() + 30
                while f"{campaign} (process {os.getpid()}) is at work on this list: waiting" not in self.out.getvalue() and time.monotonic() < end:
                    time.sleep(0.01)
                self.early = list(self.launched)
                folder.mkdir(parents=True, exist_ok=True)
                leaves(folder)
        other = threading.Thread(target=first)
        other.start()
        self.assertTrue(held.wait(30))
        code = self.run_list("--campaign", campaign, *more)[0]
        other.join()
        self.assertEqual(self.early, [])
        return code

    def test_a_list_that_is_started_twice_is_measured_once(self):
        """What the row reports is the end of either start: both say what became of the list."""
        for state, code in (("complete", 0), ("stopped", 3)):
            self.assertEqual(self.twice(state, lambda folder: (folder / week.MANIFEST).write_text(json.dumps(dict(state=state)))), code)
        self.assertEqual(self.launched, [])

    def test_a_second_start_does_what_a_killed_first_one_left(self):
        self.assertEqual(self.twice("camp1", lambda folder: (folder / "cut.log").write_text("half")), 0)
        self.assertEqual((len(self.launched), len(list((self.temp / "out/camp1").glob("cut.log.quarantine-cut-*")))), (8, 1))
        seen = []
        with patch.object(week, "measure_week", lambda args, rows: seen.append(args.minutes) or 0):
            self.assertEqual(self.twice("camp2", lambda folder: None, "--minutes", "100"), 0)
        self.assertEqual(seen, [99])   # no longer than the first one had the machine for

    def test_a_fetch_that_is_started_twice_fetches_after_the_first(self):
        with patch.object(week, "fetch_all", return_value=([], True)) as fetch:
            self.assertEqual(self.twice("camp", lambda folder: self.assertFalse(fetch.called), "--fetch-only"), 0)
            self.assertEqual(fetch.call_count, 1)

    def test_a_hung_count_takes_its_engine_with_it_even_when_only_the_parent_is_killed(self):
        script = """import os, signal, subprocess, sys, time
from pathlib import Path
import linux_answers
linux_answers.guard(Path.cwd(), time.monotonic() + (10 if sys.argv[1] == "kill" else 0.5))
signal.signal(signal.SIGTERM, signal.SIG_IGN)
engine = subprocess.Popen(["sleep", "10"])
if sys.argv[1] == "kill":
    os.kill(os.getpid(), signal.SIGKILL)
engine.wait()
"""
        for how in ("hours", "kill"):
            # The engine holds stdout open too. communicate cannot return until both are gone.
            with self.subTest(how), subprocess.Popen([sys.executable, "-c", script, how], cwd=engines.ROOT / "scripts",
                                                      stdout=subprocess.PIPE, start_new_session=True) as row:
                row.communicate(timeout=5)
                self.assertEqual(row.returncode, -9)

    def test_the_machine_is_free_when_a_list_was_killed(self):
        script = (f"import sys; sys.path[:0] = [{str(engines.ROOT / 'scripts')!r}]; import run_linux_week as week; from pathlib import Path; "
                  f"week.MODELS = Path({str(week.MODELS)!r}); lock = week.alone('killed'); lock.__enter__(); print('held', flush=True); sys.stdin.read()")
        with subprocess.Popen([sys.executable, "-B", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as other:
            self.assertEqual(other.stdout.readline(), "held\n")
            self.assertEqual((self.run_list()[0], self.launched), (4, []))
            self.assertIn(f"killed (process {other.pid}) is at work", self.out.getvalue())
            other.kill()
        self.assertEqual(self.run_list()[0], 0)

    def test_a_folder_of_another_way_of_measuring_is_not_continued(self):
        self.wrong = {"llama.cpp_org_b": KeyboardInterrupt()}
        with patch.object(cpu, "STAMP", "the way before"), self.assertRaises(KeyboardInterrupt):
            self.run_list()
        self.wrong, self.launched = {}, []
        self.assertEqual((self.run_list()[0], self.launched), (2, []))
        self.assertIn(f"was measured in another way (the way before, now {cpu.STAMP}): take another campaign name", self.out.getvalue())
        self.assertEqual(self.run_list("--campaign", "camp2")[0], 0)

    def test_another_cpu_is_another_column(self):
        self.assertEqual(self.run_list("--cpu", "Other CPU")[0], 2)
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.launched, [])

    def test_a_failed_cell_leaves_the_others(self):
        self.wrong = {"llama.cpp_org_b": ValueError("incomplete runs"), "litert-lm-cpu_org_b": cpu.Disturbed("other work ran")}
        code, manifest, _ = self.run_list()
        self.assertEqual((code, manifest["state"], manifest["cells_with_records"]), (0, "complete", 2))
        self.assertEqual(self.failures(), [
            "FAIL llama.cpp org/b native-benchmark-1024x256: incomplete runs",
            "FAIL litert-lm-cpu org/b native-benchmark-1024x256: other work ran"])

    def test_disturbed_rows_get_their_first_launches_before_their_seconds(self):
        a, b = [week.capture_stem(engines.LLAMA, f"org/{m}", cpu.NATIVE) for m in "ab"]
        self.wrong = {stem: [cpu.Disturbed("other work ran")] for stem in (a, b)}
        self.speed[a + week.TURN] = 98
        code, manifest, host = self.run_list()
        self.assertEqual((code, manifest["cells_with_records"]), (0, 4))
        self.assertNotIn("FAILURES.txt", manifest["files"])
        self.assertEqual(self.launched[6:], [a, b, a + week.TURN, b + week.TURN])
        self.assertEqual(len(list(self.folder.glob("*.jsonl"))), 8)
        first, second = host["anchors"]
        self.assertIn("first launch came after the list", first["note"])
        self.assertNotIn("note", second)
        self.assertEqual([first[key][week.SPEEDS[0]] for key in ("start", "end", "ratio")], [100, 98, 0.98])
        self.assertFalse(home.judge(manifest, host, dict(identifier=CPU, drift_pct=1, session_pct=10), {})[0])
        self.assertEqual([(r["model"], r["launch"]) for r in host["retriedLaunches"]],
                         [("org/a", "first"), ("org/b", "first"), ("org/a", "second"), ("org/b", "second")])
        self.assertEqual(host["retriedLaunches"][0]["why"], "other work ran")

    def test_missing_first_and_second_launches_follow_list_order(self):
        a, b = [week.capture_stem(engines.LLAMA, f"org/{m}", cpu.NATIVE) for m in "ab"]
        self.wrong = {stem: [cpu.Disturbed("other work ran")] for stem in (a + week.TURN, b)}
        self.run_list()
        self.assertEqual(self.launched[7:], [a + week.TURN, b, b + week.TURN])
        self.assertEqual(self.failures(), [])

    def test_only_the_disturbed_second_launch_runs_again(self):
        stem = week.capture_stem(engines.LLAMA, "org/a", cpu.NATIVE)
        self.wrong = {stem + week.TURN: [cpu.Disturbed("busy")]}
        _, manifest, host = self.run_list()
        self.assertEqual((self.launched.count(stem), self.launched.count(stem + week.TURN)), (1, 2))
        self.assertEqual((manifest["cells_with_records"], self.failures()), (4, []))
        self.assertEqual(host["anchors"][0]["ratio"][week.SPEEDS[0]], 1)
        self.assertNotIn("why", host["anchors"][0])
        self.assertEqual([r["launch"] for r in host["retriedLaunches"]], ["second"])

    def test_two_more_rounds_and_no_more(self):
        stem = week.capture_stem(engines.LLAMA, "org/b", cpu.NATIVE)
        self.wrong = {stem: cpu.Disturbed("other work ran")}
        _, manifest, host = self.run_list()
        self.assertEqual((manifest["cells_with_records"], self.launched.count(stem)), (3, 3))
        self.assertEqual([r["round"] for r in host["retriedLaunches"]], [1, 2])
        self.assertEqual(self.failures(), [f"FAIL llama.cpp org/b {cpu.NATIVE}: other work ran"])

    def test_a_disturbed_second_launch_after_a_late_start_gets_the_next_round(self):
        stem = week.capture_stem(engines.LLAMA, "org/b", cpu.NATIVE)
        self.wrong = {stem: [cpu.Disturbed("busy")], stem + week.TURN: [cpu.Disturbed("busy again")]}
        _, manifest, host = self.run_list()
        self.assertEqual((manifest["cells_with_records"], self.failures()), (4, []))
        self.assertEqual([(r["round"], r["launch"]) for r in host["retriedLaunches"]],
                         [(1, "first"), (1, "second"), (2, "second")])

    def test_no_time_for_a_disturbed_launch(self):
        stem = week.capture_stem(engines.LITERT, "org/b", cpu.NATIVE)
        self.wrong = {stem: [cpu.Disturbed("busy")]}
        self.minutes = lambda path: 1
        with patch.object(week.time, "monotonic", lambda: self.clock):
            code, manifest, host = self.run_list("--minutes", "7")
        self.assertEqual((code, manifest["cells_with_records"], self.launched.count(stem)), (0, 3, 1))
        self.assertEqual(host["retriedLaunches"], [])
        self.assertIn("busy. No time left", self.failures()[0])

    def test_a_busy_host_stops_only_the_extra_rounds(self):
        stems = [week.capture_stem(r, "org/b", cpu.NATIVE) for r in (engines.LLAMA, engines.LITERT)]
        self.wrong = {stem: [cpu.Disturbed("busy")] for stem in stems}
        self.wrong[stems[1]].append(cpu.HostBusy("the host stayed busy"))
        code, manifest, host = self.run_list()
        self.assertEqual((code, manifest["state"], manifest["cells_with_records"]), (0, "complete", 3))
        self.assertEqual(self.launched[6:], stems)
        self.assertEqual(len(host["retriedLaunches"]), 2)
        self.assertTrue(all(a["ratio"] for a in host["anchors"]))
        self.assertEqual(len(self.failures()), 2)
        self.assertIn("second launch", self.failures()[0])
        self.assertIn("host stayed busy", self.failures()[1])

    def test_a_disturbed_new_release_gets_no_extra_round(self):
        self.write("a", new="b2")
        self.wrong = {"__beside": cpu.Disturbed("busy")}
        _, manifest, host = self.run_list()
        self.assertEqual((manifest["cells_with_records"], manifest["new_release_cells"]), (2, 0))
        self.assertEqual((host["retriedLaunches"], self.failures()), ([], []))
        self.assertEqual(len(host["newReleaseFailures"]), 1)
        self.assertEqual(sum("__beside" in s for s in self.launched), 1)

    def test_a_model_file_that_is_not_the_fetched_one_is_not_measured(self):
        path = week.model_path("org/b", dict(file="b.bin", revision="a" * 40))
        for change in (lambda: path.write_bytes(b"changed"), path.unlink):
            change()
            shutil.rmtree(self.temp / "out", ignore_errors=True)
            code, manifest, _ = self.run_list()
            self.assertEqual((code, manifest["cells_expected"], manifest["cells_with_records"]), (0, 4, 2))
            self.assertEqual(len(self.failures()), 2)
        self.assertFalse([s for s in self.launched if "org_b" in s])

    def test_a_host_that_stays_busy_stops_the_list(self):
        for where, done in (("litert-lm-cpu_org_b", 3), ("__turn2", 4)):
            with self.subTest(where=where):
                shutil.rmtree(self.temp / "out", ignore_errors=True)
                self.wrong = {where: cpu.HostBusy("the host stayed busy for 900s")}
                code, manifest, _ = self.run_list()
                self.assertEqual((code, manifest["state"], manifest["cells_with_records"]), (3, "stopped", done))
                self.assertIn("stayed busy", manifest["reason"])
        shutil.rmtree(self.temp / "out")
        self.wrong = {}
        self.assertEqual(self.run_list("--minutes", "0")[0], 3)

    def test_an_anchor_that_does_not_run_again_has_no_ratio(self):
        self.wrong = {"llama.cpp_org_a_native-benchmark-1024x256__turn2": cpu.Disturbed("other work ran")}
        code, manifest, host = self.run_list()
        self.assertEqual((code, manifest["state"]), (0, "complete"))
        self.assertEqual([bool(a["ratio"]) for a in host["anchors"]], [False, True])
        self.assertEqual(host["anchors"][0]["why"], "other work ran")
        self.assertEqual(self.failures(), ["FAIL llama.cpp org/a native-benchmark-1024x256: second launch: other work ran"])

    def test_a_row_names_its_engines_threads(self):
        """cpu-threads=N reaches the launch of that row and of no other."""
        given = {}

        def capture(folder, stem, runtime, arm, path, model, task, conditions, *more, **until):
            given[stem.split("_native")[0]] = conditions["cpuThreads"]
            return self.capture(folder, stem, runtime, arm, path, model, task, conditions, *more, **until)
        self.cells.write_text(self.cells.read_text().replace("litert-lm org/b", "litert-lm org/b", 1).replace(
            "file=b.bin revision=" + "a" * 40 + " backend=cpu", "file=b.bin cpu-threads=4 revision=" + "a" * 40 + " backend=cpu"))
        with patch.object(cpu, "capture_alone", capture):
            self.assertEqual(self.run_list()[0], 0)
        self.assertEqual(given, {"llama.cpp_org_a": 2, "litert-lm-cpu_org_a": 2, "llama.cpp_org_b": 2, "litert-lm-cpu_org_b": 4})

    def test_a_model_is_told_about_thinking_as_everywhere(self):
        """llama.cpp's launch gets what the one table (run_cell.THINKING) says of the model, LiteRT-LM's gets nothing."""
        told = {}

        def capture(folder, stem, runtime, arm, path, model, task, conditions, device, thinking, *more, **until):
            told[stem.split("_native")[0]] = thinking
            return self.capture(folder, stem, runtime, arm, path, model, task, conditions, device, thinking, *more, **until)
        self.write("a", "gemma-4-b")
        with patch.object(cpu, "capture_alone", capture):
            self.assertEqual(self.run_list()[0], 0)
        self.assertEqual(told, {"llama.cpp_org_a": None, "litert-lm-cpu_org_a": None,
                                "llama.cpp_org_gemma-4-b": False, "litert-lm-cpu_org_gemma-4-b": None})

    def test_the_closing_rows_keep_their_time(self):
        """Too little time for every second launch: the anchors still close the list, the others say why they have one launch."""
        self.write(*"abcdefg")
        self.clock, self.minutes = 0.0, lambda path: 5
        with patch.object(week.time, "monotonic", lambda: self.clock):
            code, manifest, host = self.run_list("--minutes", "100")
        self.assertEqual((code, manifest["state"], manifest["cells_with_records"]), (0, "complete", 14))
        self.assertTrue(all(a["ratio"] for a in host["anchors"]))
        left_out = [line for line in self.failures() if "second launch: left out" in line]
        self.assertEqual((len(left_out), len(self.failures())), (8, 8))

    def test_a_new_release_runs_beside_the_pin(self):
        self.write(*"abcd", new="b2")
        code, manifest, host = self.run_list()
        self.assertEqual((code, manifest["cells_with_records"], manifest["cells_expected"], manifest["new_release_cells"]),
                         (0, 8, 8, 4))
        self.assertEqual(len(host["anchors"]), 2)   # the pinned releases' own
        llama = [s.replace("_native-benchmark-1024x256", "") for s in self.launched if s.startswith("llama")]
        self.assertEqual(llama[:4], ["llama.cpp_org_a", "llama.cpp_org_a__besideb2", "llama.cpp_org_b__besideb2", "llama.cpp_org_b"])

    def test_a_broken_new_release_never_touches_the_pinned_list(self):
        self.write(*"abcd", new="b2")
        self.wrong = {"__besideb2": ValueError("server failed to start")}
        code, manifest, host = self.run_list()
        self.assertEqual((code, manifest["cells_with_records"], manifest["new_release_cells"]), (0, 8, 0))
        self.assertEqual(self.failures(), [])
        self.assertEqual(len(host["newReleaseFailures"]), week.NEW_RELEASE_TRIES)
        self.assertEqual(len([s for s in self.launched if "__beside" in s]), week.NEW_RELEASE_TRIES)
        # One that was not fetched is not started at all; without the pinned one nothing is measured.
        shutil.rmtree(self.temp / "out")
        self.absent, self.launched = {"b2"}, []
        code, manifest, host = self.run_list()
        self.assertEqual((code, manifest["cells_with_records"], len(host["newReleaseFailures"])), (0, 8, 1))
        self.assertFalse([s for s in self.launched if "__beside" in s])
        # One that the list names and nobody registered is said and holds nothing up.
        shutil.rmtree(self.temp / "out")
        self.absent, self.known = set(), {}
        code, manifest, host = self.run_list()
        self.assertEqual((code, manifest["cells_with_records"], host["newReleaseFailures"]),
                         (0, 8, ["FAIL llama.cpp every cell beside=b2: b2 is not registered"]))
        shutil.rmtree(self.temp / "out")
        self.absent = {"b1"}
        self.assertEqual(self.run_list()[0], 2)
        self.assertIn("llama.cpp b1, the pinned release, does not start: ", self.out.getvalue())

    def test_a_new_release_never_takes_the_pinned_rows_time(self):
        """Fourteen pinned rows with two launches each, seven of a new release beside them. Second case: each file is larger than the
        one before and takes longer, the pinned rows alone 140 of 150 minutes, which the first launches do not show yet."""
        same, growing = (lambda path: 5), (lambda path: 1 + path.stat().st_size)
        for minutes, sizes, most, limit in ((same, dict.fromkeys("abcdefg", 1), 6, 170), (growing, {m: n for n, m in enumerate("abcdefg")}, 7, 150)):
            with self.subTest(limit=limit):
                shutil.rmtree(self.temp / "out", ignore_errors=True)
                self.write(*"abcdefg", new="b2")
                for m, size in sizes.items():
                    path = week.model_path(f"org/{m}", dict(file=f"{m}.bin", revision="a" * 40))
                    path.write_bytes(b"x" * (size + 1))
                    week.note_of(path).write_text(sha(path.read_bytes()) + "\n")
                self.clock, self.minutes, self.launched = 0.0, minutes, []
                with patch.object(week.time, "monotonic", lambda: self.clock):
                    code, manifest, host = self.run_list("--minutes", str(limit))
                self.assertEqual((code, manifest["state"], manifest["cells_with_records"], manifest["cells_expected"]), (0, "complete", 14, 14))
                self.assertTrue(all(a["ratio"] for a in host["anchors"]))
                self.assertLessEqual(self.clock, limit * 60)
                left_out = [line for line in host["newReleaseFailures"] if "left out: the pinned rows need the time" in line]
                self.assertEqual((manifest["new_release_cells"], len(left_out)), (7 - len(left_out), len(host["newReleaseFailures"])))
                self.assertTrue(0 < len(left_out) <= most, host["newReleaseFailures"])
        # Enough time: every pair runs. A chat, before the first one ran, is reckoned as half a benchmark, and a row that ran as long
        # as it took: at the largest file's time for every row neither list would have its whole new release.
        for minutes, large, chats, limit, whole in ((lambda path: 6), 1, True, 170, 8), ((lambda path: 10 if path.stat().st_size > 1 else 2), 10, False, 130, 4):
            with self.subTest(chats=chats):
                shutil.rmtree(self.temp / "out")
                self.write(*"abcd", new="b2", chats=chats)
                path = week.model_path("org/b", dict(file="b.bin", revision="a" * 40))
                path.write_bytes(b"x" * large)
                week.note_of(path).write_text(sha(path.read_bytes()) + "\n")
                self.clock, self.minutes = 0.0, minutes
                with patch.object(week.time, "monotonic", lambda: self.clock):
                    code, manifest, host = self.run_list("--minutes", str(limit))
                self.assertEqual((manifest["new_release_cells"], host["newReleaseFailures"], self.failures()), (whole, [], []))
                self.assertLessEqual(self.clock, limit * 60)
        self.minutes = lambda path: 1 + path.stat().st_size
        self.write(*"abcdefg", new="b2")
        shutil.rmtree(self.temp / "out")
        self.clock = 0.0
        with patch.object(week.time, "monotonic", lambda: self.clock):
            self.assertEqual(self.run_list("--minutes", "400")[1]["new_release_cells"], 7)

    def test_a_new_release_that_hangs_costs_no_pinned_row(self):
        """The new release's launches never end: what they may take depends on what the pinned rows need."""
        for minutes in (2.6, 3.0, 3.5, 4.4, 6.0):
            for hangs in ("__beside", "llama.cpp_org_a_native-benchmark-1024x256__beside"):
                with self.subTest(minutes=minutes, hangs=hangs):
                    shutil.rmtree(self.temp / "out", ignore_errors=True)
                    self.write(*"abcdefg", new="b2")
                    self.clock, self.minutes, self.hangs, self.launched = 0.0, lambda path: minutes, hangs, []
                    with patch.object(week.time, "monotonic", lambda: self.clock):
                        code, manifest, host = self.run_list("--minutes", "110")
                    self.assertEqual((code, manifest["state"], manifest["cells_with_records"]), (0, "complete", 14))
                    self.assertTrue(all(a["ratio"] for a in host["anchors"]))
                    self.assertLessEqual(self.clock, 110 * 60)
                    if minutes == 2.6:   # one that hung does not make the healthy ones look too long for the time that is left
                        self.assertEqual(manifest["new_release_cells"], 0 if hangs == "__beside" else 6)
        # Cut after its first launch and started again: nothing says yet how long one takes.
        self.assertEqual(self.launched[0], "llama.cpp_org_a_native-benchmark-1024x256")
        for path in self.folder.iterdir():
            if not path.name.startswith(self.launched[0] + "."):
                path.unlink()
        self.clock, self.minutes, self.hangs = 0.0, lambda path: 6.0, "__beside"
        with patch.object(week.time, "monotonic", lambda: self.clock):
            code, manifest, host = self.run_list("--minutes", "110")
        self.assertEqual((code, manifest["state"], manifest["cells_with_records"]), (0, "complete", 14))

    def test_a_host_that_is_busy_for_the_new_release_does_not_stop_the_list(self):
        self.write(*"ab", new="b2")
        self.wrong = {"__besideb2": cpu.HostBusy("the host stayed busy for 9s")}
        code, manifest, host = self.run_list()
        self.assertEqual((code, manifest["state"], manifest["cells_with_records"], manifest["new_release_cells"]), (0, "complete", 4, 0))
        self.assertIn("stayed busy", host["newReleaseFailures"][0])

    def test_a_rehearsal_says_so(self):
        self.write("Qwen3-0.6B", "b", anchor="Qwen3-0.6B")
        with patch.object(cpu, "OTHERS_LIMIT", 0.5), patch.object(week.os, "sched_getaffinity", return_value={1, 5}, create=True), \
                patch.object(week.os, "sched_setaffinity", create=True) as pin:
            code, manifest, host = self.run_list("--rehearsal")
        self.assertEqual((code, manifest["state"], manifest["cells_expected"]), (0, "rehearsal", 2))
        self.assertGreater(host["othersLimitCores"], 0.5)
        self.assertEqual(pin.call_args.args, (0, {5}))

    def test_steady_passes(self):
        self.speed = {f"llama.cpp_org_a_native-benchmark-1024x256__pass0{i}": v for i, v in ((1, 100), (2, 104), (3, 98))}
        with patch.object(week.time, "sleep") as pause:
            code, manifest, host = self.run_list("--steady", "3", "--over", "60", "--models", "org/a")
        self.assertEqual((code, manifest["state"], host["anchors"]), (0, "steady", []))
        self.assertEqual([round(call.args[0] / 60) for call in pause.call_args_list], [0, 20, 40])
        llama, litert = json.loads((self.folder / "STEADY.json").read_text())
        self.assertEqual((llama["runtime"], llama["promptTokensPerSecond"]["median"], llama["promptTokensPerSecond"]["spreadPct"]),
                         ("llama.cpp", 100, 6.0))
        self.assertEqual((litert["decodeTokensPerSecond"]["spreadPct"], len(litert["passes"])), (0, 3))
        shutil.rmtree(self.temp / "out")
        self.wrong = {"llama.cpp_org_a_native-benchmark-1024x256__pass02": cpu.Disturbed("other work ran")}
        self.assertEqual(self.run_list("--steady", "3", "--models", "org/a")[0], 0)
        self.assertEqual([len(line["passes"]) for line in json.loads((self.folder / "STEADY.json").read_text())], [2, 3])
        self.assertEqual(self.failures(), ["FAIL llama.cpp org/a native-benchmark-1024x256: pass 2: other work ran"])


class ReaderTest(Quiet):
    """A Linux session in the shared readers: the session check, the summary, the tables' headline."""
    CELLS = ["linux llama.cpp org/a short-chat runs=4 file=a.gguf context-tokens=2048 revision=" + "a" * 40,
             "linux litert-lm org/a native-benchmark-1024x256 backend=cpu runs=4 file=a.litertlm context-tokens=2048 revision=" + "a" * 40]
    REPLY = "On-device AI keeps a recording on the phone, works without a network, and answers without a round trip."

    def path(self, name):
        """As SESSION.json names a file, from the checkout: an absolute one would hold the account's name."""
        return os.path.relpath(self.temp / name, engines.ROOT)

    # the session runs the releases pinned now, so its day is no earlier than theirs (environment.lock.json)
    LOCK = json.loads((engines.ROOT / "environment.lock.json").read_text())["arms"]
    DAY = max("2026-12-23", LOCK["litert-lm"]["mac"]["since"], LOCK["llama.cpp"]["since"])

    def session(self, *beside, reply=REPLY, day=DAY, more=0):
        name = f"{day}-dashboard-v1-linux-cpu-0600-linux"
        folder = self.temp / name
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        (self.temp / "list.cells").write_text("\n".join(self.CELLS + [f"{self.CELLS[0]} beside={tag}" for tag in beside]) + "\n")
        pins = engines.releases()
        for runtime, task, tag in ((engines.LLAMA, week.SHORT, None), (engines.LITERT, cpu.NATIVE, None),
                                   *((engines.LLAMA, week.SHORT, tag) for tag in beside)):
            native, fast = task == cpu.NATIVE, 100 if tag else more
            runs = [(dict(promptTokenCount=1024 if native else 20, generatedTokenCount=256 if native else 30,
                          promptTokensPerSecond=100.0 + fast + i, decodeTokensPerSecond=10.0 + fast + i), None if native else reply,
                     dict(othersCores=0.1, othersCoresPeak=0.2, loadAverage=[1, 1, 1]), i == 0) for i in range(4)]
            stem = week.capture_stem(runtime, "org/a", task, tag)
            (folder / f"{stem}.log").write_text("log\n")
            asset = dict(pins[runtime], tag=tag or pins[runtime]["tag"])
            if runtime == engines.LITERT:
                directory = cpu.cpu_weights.folder(asset["tag"], asset["artifact_sha256"], "b" * 64)
                directory.mkdir(parents=True, exist_ok=True)
                path = directory / "a.xnnpack_cache"
                path.write_bytes(b"weights")
                (folder / f"{stem}.log").write_text(f"XNNPack weight cache loaded from '{path}'")
            with patch.object(cpu, "llama_runs", return_value=runs), patch.object(cpu, "litert_runs", return_value=runs):
                cpu.launch(folder, stem, runtime, week.ARMS[runtime], Path("m"),
                           dict(id="org/a", file="a.gguf", quantization="Q4_K_M", sha256="b" * 64), task,
                           dict(cpusAllowedList="0,1", cpuThreads=2, contextTokens=2048, maxOutputTokens=256), dict(systemName="Linux", modelIdentifier=CPU),
                           None, asset, (Path("llama-server"), asset["tag"]), 1)
        (folder / "SESSION.json").write_text(json.dumps(dict(
            schema="dashboard-job-session.v1", job="dashboard-v1", campaign=f"results/raw/{name}", phase="payload", attempt=1,
            cells=self.path("list.cells"), device_key="linux-cpu", device_display="Linux",
            device_identifier=CPU, platform="linux", started=f"{day} 06:00:00", ended=f"{day} 07:00:00", admitted=True,
            verdict="COMPLETED", reason="ok", anchor=None, own_anchor="its first rows read the same at its end", runner_exit=0,
            cells_expected=2, cells_with_records=2)))
        return self.check_session(folder)

    def check_session(self, folder):
        done = subprocess.run([sys.executable, "-B", str(engines.ROOT / "scripts/session_check.py"), str(folder), "--no-text-screen", "--user", "nobody",
                               "--json", str(self.temp / "check.json")], capture_output=True, text=True)
        return folder, done.returncode, done.stdout + done.stderr

    def test_the_session_check_after_extra_rounds(self):
        """Use the host's records, manifest and anchors all the way through collection and the session check."""
        self.use(patch.object(week, "MODELS", self.temp / "models"))
        self.use(patch.object(week, "private_words", return_value=[]))
        self.use(patch.object(week, "host_facts", return_value=dict(cpu=CPU, harnessStamp=cpu.STAMP)))
        cells = self.temp / "list.cells"
        cells.write_text(QWEN + " anchor=1\n" + QWEN.replace("org/a", "org/b").replace("a.gguf", "b.gguf") + "\n")
        rows = week.read_cells(cells)
        for _, model, _, opts in rows:
            path = week.model_path(model, opts)
            path.parent.mkdir(parents=True)
            path.write_bytes(b"model")
            week.note_of(path).write_text(sha(b"model"))
        asset = engines.releases()[engines.LLAMA]
        conditions = dict(cpusAllowedList="0,1", cpuThreads=2, contextTokens=2048, maxOutputTokens=256)
        entry = dict(identifier=CPU, display="Linux", drift_pct=5, session_pct=10, parts=[dict(cells=self.path("list.cells"))])
        with patch.object(job, "LOG_DIR", self.temp / "logs"):
            firing = home.Firing({}, entry, dict(linux_host="box", linux_queue="queue"), argparse.Namespace())
        firing.raw = self.temp / "raw"
        firing.state = dict(campaign=f"{self.DAY}-dashboard-v1-linux-cpu-0600-linux")
        self.use(patch.object(firing.host, "private_words", return_value=[]))

        def runs(argv, env, task, thinking, log, *args):
            tries[log.name] = n = tries.get(log.name, 0) + 1
            log.write_text(f"try {n}")
            busy = n <= cpu.LAUNCHES or (missing and "org_b" in log.name)
            for i in range(cpu.RUNS):
                metrics = dict(promptTokenCount=1024, generatedTokenCount=256, promptTokensPerSecond=100, decodeTokensPerSecond=10)
                yield metrics, None, dict(notAlone="other work ran") if busy else {}, i == 0

        self.use(patch.object(cpu, "llama_runs", runs))
        for missing in (False, True):
            tries = {}
            args = argparse.Namespace(out=self.temp / str(missing), campaign=firing.state["campaign"], minutes=30, max_wait=60)
            run = week.Week(args, rows, dict(systemName="Linux", modelIdentifier=CPU), conditions,
                            {engines.LLAMA: [asset]}, {asset["tag"]: (Path("llama-server"), asset["tag"])})
            run.folder.mkdir(parents=True)
            run.close("complete", drift=run.run())
            with patch.object(firing.host, "bring", lambda name, room: shutil.copytree(run.folder, room / name)):
                session, folder = firing.collect("done")
            self.assertTrue(session["admitted"], session["reason"])
            self.assertEqual(session["cells_with_records"], 1 if missing else 2)
            _, code, said = self.check_session(folder)
            if missing:
                self.assertIn("HOLD 1", said)
                self.assertIn("partial", said)
                self.assertIn("failures", said)
            else:
                self.assertEqual(code, 0, said)
                self.assertIn("PASS 1  HOLD 0", said)
                self.assertEqual(len(list(folder.glob("*.jsonl"))), 4)

    def test_a_whole_session_passes_the_check(self):
        folder, code, said = self.session()
        self.assertEqual(code, 0, said)
        self.assertIn("PASS 1  HOLD 0", said)
        for path in folder.glob("*.jsonl"):   # one of each engine: no helper model guessed ahead
            self.assertEqual({json.loads(line)["conditions"]["speculativeDecoding"] for line in path.open()}, {False}, path.name)

    def test_the_second_launch_of_a_row_counts(self):
        """The records of ...__turn2 belong to their row: no file outside the list, and the median is that of the six warm runs."""
        folder, _, _ = self.session()
        first = folder / "litert-lm-cpu_org_a_native-benchmark-1024x256.jsonl"
        records = [json.loads(line) for line in first.read_text().splitlines()]
        for minute, record in enumerate(records):
            record.update(id=f"second-{minute}", timestamp=f"2026-12-23T23:0{minute}:00+00:00")
            record["metrics"]["decodeTokensPerSecond"] += 10
        first.with_name(first.name.replace(".jsonl", "__turn2.jsonl")).write_text("\n".join(map(json.dumps, records)) + "\n")
        first.with_name(first.name.replace(".jsonl", "__turn2.log")).write_text("log\n")
        done = subprocess.run([sys.executable, "-B", str(engines.ROOT / "scripts/session_check.py"), str(folder), "--no-text-screen", "--user", "nobody"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("PASS 1  HOLD 0", done.stdout)
        self.table()
        with (self.temp / "table/dashboard-v1.csv").open(newline="") as fh:
            row = next(r for r in csv.DictReader(fh) if r["task"] == cpu.NATIVE)
        self.assertEqual((row["status"], row["decode_tps"]), ("measured", "17.0"))   # 11, 12, 13 and 21, 22, 23

    def test_a_release_beside_the_pin_is_not_a_wrong_stamp(self):
        self.assertEqual(self.session("b99999")[1], 0)
        folder, _, _ = self.session("b99999")
        record = json.loads((folder / "llama.cpp_org_a_short-chat__besideb99999.jsonl").read_text().splitlines()[0])
        self.assertEqual(record["engineVersion"], "b99999")
        for path in folder.glob("*__beside*"):   # the same stamp on the pinned row's file is held
            path.rename(path.with_name(path.name.replace("__besideb99999", "")))
        done = subprocess.run([sys.executable, "-B", str(engines.ROOT / "scripts/session_check.py"), str(folder), "--no-text-screen"],
                              capture_output=True, text=True)
        self.assertIn("engine-stamp", done.stdout)

    def table(self):
        """{arm: (status, decode speed)} of the short-chat rows as the shared table shows them."""
        summary = self.temp / "summary"
        job.build_summary.build_device(raw_dirs=[str(self.temp)], out_dir=str(summary))
        (self.temp / "schedule.json").write_text(json.dumps(dict(devices={"linux-cpu": dict(
            platform="linux", display="Linux", identifier=CPU)})))
        subprocess.run([sys.executable, "-B", str(engines.ROOT / "scripts/render_dashboard.py"), "--cells", str(self.temp / "list.cells"),
                        "--summary-csv", str(summary / "device-runs.csv"), "--schedule", str(self.temp / "schedule.json"),
                        "--raw-dir", str(self.temp), "--md", str(self.temp / "t.md"), "--out-dir", str(self.temp / "table")],
                       check=True, capture_output=True)
        with (self.temp / "table/dashboard-v1.csv").open(newline="") as fh:
            return {r["arm"]: (r["status"], r["decode_tps"]) for r in csv.DictReader(fh) if r["task"] == week.SHORT}

    def test_each_release_keeps_its_own_number_in_the_table(self):
        self.session("b99999")
        self.assertEqual(self.table(), {"llama.cpp": ("measured", "12.0"), "llama.cpp b99999": ("measured", "112.0")})

    def test_two_ways_of_measuring_never_share_a_number(self):
        """The same release and the same file, a week apart and measured in another way: the table takes the newer list alone."""
        with patch.object(cpu, "STAMP", "the way before"), patch.object(cpu, "LLAMA_STAMP", "the way before"):
            self.session(day="2026-12-16", more=50)
        self.assertEqual(self.table()["llama.cpp"], ("measured", "62.0"))
        self.session()
        self.assertEqual(self.table()["llama.cpp"], ("measured", "12.0"))   # of both lists together it would be 37.0
        with (self.temp / "summary/device-runs.csv").open(newline="") as fh:
            ways = {(r["campaign"][:10], r["harness_stamp"]) for r in csv.DictReader(fh)}
        self.assertEqual(ways, {("2026-12-16", "the way before"), (self.DAY, cpu.STAMP), (self.DAY, cpu.LLAMA_STAMP)})

    def test_the_history_page_and_the_digest_show_the_column(self):
        folder, _, _ = self.session("b99999")
        raw = self.temp / "results/raw"
        raw.mkdir(parents=True)
        shutil.move(folder, raw / folder.name)
        for command, name, codes in (("page", "index.html", (0,)), ("digest", "changes.json", (0, 10))):
            done = subprocess.run([sys.executable, "-B", str(engines.ROOT / "scripts/history_page/history.py"), command, "--results", str(self.temp / "results")],
                                  capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k != "CI"})
            self.assertIn(done.returncode, codes, done.stdout[-500:] + done.stderr[-1500:])
            text = (self.temp / "results/page" / name).read_text()
            if command == "page":
                self.assertIn(CPU, text)
                self.assertNotIn("nan", text.lower().replace("nano", ""))

    def test_broken_replies_give_no_number_and_hold_nobody_else(self):
        _, code, said = self.session(reply="<pad>" * 60)
        self.assertEqual(code, 0, said)
        notes = json.loads((self.temp / "check.json").read_text())["dirs"][0]["notes"]
        self.assertTrue([n for n in notes if n.startswith("screened text-fail: ") and "4 of 4 runs FAIL" in n], notes)
        self.assertEqual(self.table(), {"llama.cpp": ("text-fail", "")})

    def test_the_headline_is_the_warm_median(self):
        self.assertEqual(job.REGIME["linux"], "warm")
        self.assertEqual(job.CSV_PLATFORM["linux"], "linux")


SSH = '''#!/usr/bin/env python3
import os, subprocess, sys
args = sys.argv[1:]
if args[0] == "-G":
    print("user me\\nhostname 192.0.2.7")
    sys.exit()
while args[0] == "-o":
    args = args[2:]
host, command = args
assert host == "box"
if os.path.exists(os.environ["FAKE"] + "/down"):
    sys.exit("ssh: connect to host 192.0.2.7: timed out")
more = {}
if os.path.exists(os.environ["FAKE"] + "/cut") and "tar -x" in command:
    import io, tarfile
    sent = sys.stdin.buffer.read()
    more = dict(input=sent[:tarfile.open(fileobj=io.BytesIO(sent)).getmembers()[-1].offset])
sys.exit(subprocess.run(["bash", "-c", command], env=dict(os.environ, HOME=os.environ["FAKE"]), cwd=os.environ["FAKE"], **more).returncode)
'''
QUEUE = '''#!/usr/bin/env python3
import json, os, sys
path = os.environ["FAKE"] + "/queue.json"
data = json.load(open(path))
verb, name = sys.argv[1:3]
data["calls"].append(sys.argv[1:])
kind = "answers" if name.endswith("-answers") else "fetch" if name.endswith("-fetch") else "measure"
code, said = 0, ""
if verb == "enter":
    code = 1 if kind in data["refuses"] else 0
elif verb == "state":
    turns = data[kind]
    said = turns.pop(0) if len(turns) > 1 else turns[0]
elif verb == "withdraw":
    code = 0 if data["withdraws"] else 1
elif verb == "free":
    code, said = data["free"]
json.dump(data, open(path, "w"))
print(said)
sys.exit(code)
'''


class Home(Quiet):
    """A whole firing against a host that is a folder and a queue that is a file."""

    def setUp(self):
        super().setUp()
        self.host = self.temp / "host"
        self.root = self.temp / "repo"
        self.logs = self.root / "logs/dashboard-job"
        for path in (self.host / "bench-linux/out", self.root / "results/raw", self.root / "ops/dashboard-v1"):
            path.mkdir(parents=True)
        for name in home.KIT:
            path = self.root / name
            if "." in name:
                path.write_text("{}")
            else:
                path.mkdir(exist_ok=True)
                (path / "file").write_text(name)
        subprocess.run("git init -q && git add . && git -c user.name=t -c user.email=t@t commit -qm t", shell=True,
                       cwd=self.root, check=True)
        for name, text in (("ssh", SSH), ("queue", QUEUE)):
            (self.temp / name).write_text(text)
        (self.root / "ops/local-paths.json").write_text(json.dumps(
            dict(linux_host="box", linux_queue=f"{sys.executable} {self.temp / 'queue'}")))
        self.schedule = dict(slots=[dict(at="13:00", weekday="sat", only="linux-cpu"), dict(at="23:00")], devices={"linux-cpu": dict(
            display="Example CPU (Linux)", identifier=CPU, platform="linux", parts=[dict(tag="cpu", cells="matrices/list.cells")], wait_minutes=240,
            drift_pct=5, session_pct=10, fetch=dict(minutes=60, memory_gib=2, disk_gib=24),
            measure=dict(minutes=120, memory_gib=12, disk_gib=1))})
        (self.root / "ops/dashboard-v1/schedule.json").write_text(json.dumps(self.schedule))
        self.use(patch.dict(os.environ, FAKE=str(self.host), BENCH_QUIET_TOOLS=str(self.temp / "none"), BENCH_LINUX_SSH=f"{sys.executable} {self.temp / 'ssh'}"))
        self.use(patch.multiple(home, ROOT=self.root, SCHEDULE=self.root / "ops/dashboard-v1/schedule.json", POLL_S=0))
        self.use(patch.multiple(job, ROOT=str(self.root), LOG_DIR=str(self.logs), LOCAL_PATHS=str(self.root / "ops/local-paths.json"),
                                _LOG=None))
        self.post_sitting = job.post_sitting
        self.post = self.use(patch.object(job, "post_sitting", autospec=True, side_effect=self.commit))   # takes what the real one takes
        self.clock = 0.0
        self.use(patch.object(home.time, "sleep"))
        self.use(patch.object(home.time, "monotonic", self.tick))
        self.at = datetime.datetime(2027, 1, 6, 13, 0).astimezone()   # a Wednesday
        self.use(patch.object(home, "now", lambda: self.at))
        self.queue()

    def commit(self, code, dirs, dry, extra=(), *, gate=None, on_start=None):
        """What a post that goes through leaves: the dirs in a commit, and its line in the post's ledger."""
        if code == 0 and dirs and not dry and not job.NO_POST:
            if on_start:
                on_start()
            subprocess.run("git add -f -- " + " ".join(dirs) + " && git -c user.name=t -c user.email=t@t commit -qm post", shell=True,
                           cwd=self.root, check=True)
            sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()
            dashboard_post.write_ledger(self.root, {"dirs": " ".join(os.path.basename(d) for d in dirs), "bench_commit": sha, "note": "red: none"})

    def tick(self):
        self.clock += 600   # ten minutes pass between two looks at the clock
        return self.clock

    def queue(self, fetch=("done",), measure=("waiting", "running", "done"), refuses=(), withdraws=True, free=(0, "nobody has it"), answers=("done",)):
        (self.host / "queue.json").write_text(json.dumps(dict(
            fetch=list(fetch), measure=list(measure), answers=list(answers), refuses=list(refuses), withdraws=withdraws, free=list(free), calls=[])))

    def calls(self, verb):
        return [c for c in json.loads((self.host / "queue.json").read_text())["calls"] if c[0] == verb]

    def result(self, campaign=None, state="complete", ratio=0.99, start=100.0, cpu_name=CPU, new=False, text="log",
               anchors=True, tag="b1", rows=15, stamp="alone-v1"):
        """What the host's half leaves in its folder."""
        campaign = campaign or f"{self.at:%F}-dashboard-v1-linux-cpu-{self.at:%H%M}-linux"
        folder = self.host / "bench-linux/out" / campaign
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        tags = [dict(tag=tag, sha256="s")] + ([dict(tag="b2", sha256="t")] if new else [])
        speeds = lambda v: dict(promptTokensPerSecond=v, decodeTokensPerSecond=v / 10)
        (folder / "x.jsonl").write_text("{}\n")
        (folder / "x.log").write_text(text)
        (folder / "HOST.json").write_text(json.dumps(dict(
            cpu=cpu_name, started=f"{self.at:%F}T04:00:00+00:00", ended=f"{self.at:%F}T05:00:00+00:00", othersLimitCores=0.5,
            harnessStamp=stamp, systemBuild="#1",
            engines={"llama.cpp": tags}, newReleaseFailures=[], anchors=[dict(
                runtime="llama.cpp", model="org/a", start=speeds(start), end=ratio and speeds(start * ratio),
                ratio=ratio and speeds(ratio) | dict(decodeTokensPerSecond=ratio), why="other work ran")][:anchors])))
        if rows < 15:
            (folder / "FAILURES.txt").write_text("".join(f"FAIL llama.cpp org/m{n} short-chat: its model file is missing\n" for n in range(15 - rows)))
        files = {p.name: sha(p.read_bytes()) for p in folder.iterdir()}
        (folder / home.MANIFEST).write_text(json.dumps(dict(
            schema=home.SCHEMA, campaign=campaign, state=state, reason="the host stayed busy", cells_expected=15,
            cells_with_records=rows, new_release_cells=15 if new else 0, files=files)))
        return folder

    def fire(self, *args):
        code = home.firing(self.schedule, "linux-cpu", self.schedule["devices"]["linux-cpu"], argparse.Namespace(
            device="auto" if "--timer" in args else "linux-cpu", dry_run="--dry-run" in args, rehearse="--rehearse" in args,
            no_post="--no-post" in args, trial="--trial" in args, release_morning="--release-morning" in args))
        job._unlock(".job.lock.linux-cpu")   # as the end of a firing's process does
        try:
            lines = (self.logs / "ledger.tsv").read_text().splitlines()
        except OSError:
            lines = [""]
        self.lines = lines[1:]
        return code, dict(zip(lines[0].split("\t"), lines[-1].split("\t")))

    def later(self, **delta):
        self.at += datetime.timedelta(**delta)

    def raw(self):
        return sorted(p.name for p in (self.root / "results/raw").iterdir())


class AnswerTimeTest(unittest.TestCase):
    def test_the_guard_leaves_time_for_the_last_reply_and_manifest(self):
        import linux_answers as linux
        with patch.object(time, "time", return_value=10000), patch.object(time, "monotonic", return_value=0):
            self.assertEqual(linux.deadlines(0, 1, 15000), (3600, 2700))
            self.assertEqual(linux.deadlines(0, 1, 10600), (600, 300))
            self.assertEqual(linux.deadlines(0, 0.6), (2160, 1260))


class CountTest(Home):
    def setUp(self):
        super().setUp()
        self.entry = self.schedule["devices"]["linux-cpu"]
        self.entry["answers"] = {"hours": 8, "max_gb": 4}
        self.folder = self.result()
        self.name = self.folder.name + "-answers"
        stored = min((engines.ROOT / "results/school-maths").glob("*/llama.cpp*__cpu.jsonl"))
        self.record = json.loads(stored.read_text())
        self.rel = self.record["date"] + "/" + stored.name
        self.path = "results/school-maths/" + self.rel
        # The stand-in host sends the report we give it, even a bad count with a matching digest.
        for rel in home.ANSWER_INPUTS:
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix:
                path.touch()
            else:
                path.mkdir()
                (path / "file").touch()
        for name in ("public-files.tsv", "tracked-models.json"):
            shutil.copy(engines.ROOT / "models" / name, self.root / "models")
        (self.root / "scripts/linux_answers.py").write_text(
            "import os, sys\nassert sys.argv[2] == '--read'\nprint(open(os.environ['FAKE'] + '/report').read())\n")
        subprocess.run("git add . && git -c user.name=t -c user.email=t@t commit -qm inputs", shell=True,
                       cwd=self.root, check=True)
        self.report(self.record)
        self.queue()

    def report(self, record, notes=()):
        line = json.dumps(record) + "\n"
        (self.host / "report").write_text(json.dumps(dict(campaign=self.name, notes=notes, records={self.rel: line},
                                                         files={self.rel: sha(line.encode())})))

    def mornings(self):
        self.entry["answers"]["free_mornings"] = True
        self.entry["release_mornings"] = {"on": True}
        self.use(patch.object(home, "named_releases", return_value={}))
        self.use(patch.object(home.release_morning, "moved", return_value=[]))
        self.note = self.logs / "linux-week.json"

    def morning(self, *args):
        return self.fire("--timer", "--release-morning", *args)

    def test_only_the_clock_with_the_switch_on_counts_a_free_morning(self):
        self.mornings()
        for value in (None, False, "true"):
            self.entry["answers"].pop("free_mornings", None)
            if value is not None:
                self.entry["answers"]["free_mornings"] = value
            self.assertEqual(self.morning()[1]["verdict"], "NOTHING")
        self.entry["answers"]["free_mornings"] = True
        self.morning("--trial")
        self.fire("--release-morning")
        self.fire("--timer", "--rehearse", "--release-morning")
        self.morning("--dry-run")
        self.assertIn("would enter bench-", self.out.getvalue())
        self.assertFalse(self.note.exists())
        self.assertEqual(self.calls("enter"), [])
        code, line = self.morning()
        self.assertEqual((code, line["campaign"], line["verdict"], self.raw()), (0, "", "NOTHING", []))
        self.assertEqual(line["reason"], "no release waits for a morning; counting for up to 8 hours")
        row, = self.calls("enter")
        self.assertNotIn("--alone", row)
        self.assertNotIn("--after", row)
        self.assertEqual(row[row.index("--minutes") + 1], "480")
        self.assertIn("scripts/linux_answers.py", row[-1])
        self.assertIn("--hours 8 --max-gb 4", row[-1])
        self.assertEqual(self.calls("free"), [])
        self.assertFalse((self.logs / "linux-cpu-release.json").exists())

    def test_a_finished_week_brings_home_the_count_before_starting_another(self):
        import night_report
        self.mornings()
        self.queue(answers=["running", "waiting", "waiting", "done"])
        self.fire("--timer")
        self.later(days=3)
        self.fire("--trial", "--timer")
        self.fire()
        self.assertEqual(len(self.calls("enter")), 3)
        code, line = self.fire("--timer")
        self.assertEqual((code, line["verdict"], line["campaign"], self.raw()), (0, "OK", "", [self.folder.name]))
        self.assertIn("nothing due: this week's list is ", line["reason"])
        self.assertIn("brought home one count; counting for up to 8 hours", line["reason"])
        self.assertTrue(night_report.no_sitting(dict(line, words=line["reason"])))
        self.assertEqual(len(self.calls("enter")), 4)
        self.name = self.calls("enter")[-1][1].removeprefix("bench-")
        (self.host / "report").write_text(json.dumps(dict(campaign=self.name, files={}, notes=["No counts missing."])))
        self.later(days=1)
        line = self.morning()[1]
        self.assertIn("No counts missing.; counting for up to 8 hours", line["reason"])
        self.assertEqual(len(self.calls("enter")), 5)

    def test_a_count_entered_before_the_switch_went_off_comes_home_and_no_other_starts(self):
        self.mornings()
        self.morning()
        self.name = self.calls("enter")[0][1].removeprefix("bench-")
        self.report(self.record)
        del self.entry["answers"]
        self.queue(answers=["running", "done"])
        self.later(days=1)
        self.assertIn("still pending", self.morning()[1]["reason"])
        self.later(days=1)
        self.assertIn("brought home one count", self.morning()[1]["reason"])
        self.assertEqual(json.loads(self.note.read_text())["answers"], {})
        self.later(days=1)
        self.assertNotIn("count", self.morning()[1]["reason"])
        self.assertEqual(self.calls("enter"), [])

    def test_no_count_until_the_queue_answers_and_every_earlier_row_is_over(self):
        self.mornings()
        self.logs.mkdir(exist_ok=True, parents=True)
        for state in ("waiting", "running", "unreadable"):
            for release in (False, True):
                self.note.write_text(json.dumps(dict(campaign="earlier", names=dict(fetch="f-fetch", measure="m"),
                                                     release_morning={"llama.cpp": ["b1"]} if release else None)))
                self.queue(measure=["gone"] if release else [state], fetch=[state])
                self.morning()
                self.assertEqual(self.calls("enter"), [])
        self.note.write_text(json.dumps(dict(failures=dict(machine=home.TRIES))))
        self.assertIn("waits for a person", self.morning()[1]["reason"])
        self.assertEqual(self.calls("enter"), [])
        self.note.write_text("{}")
        self.queue(answers=["waiting", "running", "unreadable", "gone"])
        self.morning()
        for _ in range(3):
            self.later(days=1)
            self.assertIn("still pending", self.morning()[1]["reason"])
            self.assertEqual(len(self.calls("enter")), 1)
        (self.host / "report").write_text("null")
        self.later(days=1)
        self.morning()
        self.assertEqual(len(self.calls("enter")), 2)

    def test_a_count_gives_way_to_a_list_by_hand_that_same_minute(self):
        (self.host / "report").write_text("null")       # it left no manifest
        self.mornings()
        self.queue(answers=["running", "failed", "waiting"], withdraws=False)
        self.morning()
        self.assertEqual(len(self.calls("enter")), 1)
        count, = self.calls("enter")
        name = count[1].removeprefix("bench-")
        self.assertNotEqual(name, self.name)
        self.assertTrue(name.endswith("-answers"))
        self.assertIn(f"--until {int((self.at + datetime.timedelta(days=1)).timestamp()) - 60}", count[-1])
        original = home.Queue.enter

        def enter(queue, row, *args, **kwargs):
            self.assertTrue((self.host / home.HOST_FOLDER / "out" / name / "stop").exists())
            original(queue, row, *args, **kwargs)

        with patch.object(home.Queue, "enter", enter):
            line = self.fire()[1]
        self.assertEqual(line["campaign"], f"results/raw/{self.folder.name}")
        self.assertIn(f"{name} gave way to a measurement", line["reason"])
        self.assertNotIn("failed", line["reason"])
        self.assertEqual(json.loads(self.note.read_text())["gave_way"], [])
        _, fetch, measure, after = self.calls("enter")
        self.assertIn("--alone", measure)
        self.assertEqual(after[1], "bench-" + self.name)
        self.assertNotIn(count[1], fetch + measure + after)
        kit = json.loads(self.note.read_text())["answers"][self.name]
        self.assertTrue((self.host / kit).is_dir())

    def test_a_release_takes_back_a_waiting_count_even_if_the_machine_is_then_busy(self):
        self.mornings()
        self.morning()
        self.assertEqual(len(self.calls("enter")), 1)
        count, = self.calls("enter")
        self.queue(answers=["waiting", "gone"], free=(1, "booked"))
        (self.host / "report").write_text("null")
        paths = self.root / "ops/local-paths.json"
        paths.write_text(json.dumps(dict(json.loads(paths.read_text()), linux_clear="clear-host")))
        self.entry["clear_hours"] = [{"release_morning": True, "from": "13:00", "until": "16:00"}]
        self.later(days=1)
        old = dict(cells="matrices/list.cells", releases={"llama.cpp": ["b1"]})
        with patch.object(home.release_morning, "admitted", return_value=[(None, old)]), \
                patch.object(home, "named_releases", return_value={"llama.cpp": ["b2"]}):
            line = self.morning()[1]
        self.assertIn("booked", line["reason"])
        self.assertEqual(self.calls("withdraw"), [["withdraw", count[1]]])
        self.assertEqual((line["verdict"], self.calls("enter")), ("NOTHING", []))

    def test_only_finished_count_folders_go_and_a_shared_kit_waits(self):
        (self.host / "report").write_text("null")       # it left no manifest
        self.mornings()
        self.morning()
        self.assertTrue(self.note.exists())
        name, kit = next(iter(json.loads(self.note.read_text())["answers"].items()))
        top = self.host / home.HOST_FOLDER
        old, other = top / "out" / name, top / "out" / self.name
        keep = [top / "answers", top / "kit-abc-answers", Path(str(self.host / kit) + ".part"), self.folder,
                top / "out" / (name + "-copy"), top / "out/note-answers"]
        for p in [old, other, *keep]:
            p.mkdir(exist_ok=True)
            (p / "keep").touch()
        self.note.write_text(json.dumps(dict(answers={name: kit, self.name: kit, "note-answers": "bench-linux/kit-abc-answers"})))
        self.queue(answers=["failed", "running", "failed"])
        self.morning()
        self.assertFalse(old.exists())
        self.assertTrue(other.is_dir() and (self.host / kit).is_dir())
        self.assertEqual(self.calls("enter"), [])
        self.fire("--release-morning")
        self.assertFalse(other.exists() or (self.host / kit).exists())
        for p in keep:
            self.assertTrue((p / "keep").is_file(), p)

    def test_the_next_morning_retries_a_lost_connection_and_an_unfinished_post(self):
        self.mornings()
        down = self.host / "down"
        down.touch()
        self.assertIn("could not start the count", self.morning()[1]["reason"])
        self.assertEqual(self.calls("enter"), [])
        down.unlink()
        self.morning()
        self.name = self.calls("enter")[0][1].removeprefix("bench-")
        self.report(self.record)
        self.later(days=1)
        down.touch()
        self.assertIn("could not read", self.morning()[1]["reason"])
        self.assertEqual(len(self.calls("enter")), 1)
        down.unlink()
        self.post.side_effect = lambda *a, on_start, **kw: on_start()
        line = self.morning()[1]
        self.assertIn("brought home one count; counting for up to 8 hours", line["reason"])
        self.assertEqual(self.post.call_args.args, (0, [self.path], False, ["--answers"]))
        self.queue(answers=["running"])
        self.post.side_effect = self.commit
        self.later(days=1)
        self.assertIn("the post of --answers", self.morning()[1]["reason"])
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(job.owed_posts(home.KEY), [])

    def test_a_failed_row_that_wrote_its_manifest_still_brings_its_counts_home(self):
        self.mornings()
        self.morning()
        self.name = self.calls("enter")[0][1].removeprefix("bench-")
        self.report(self.record)
        self.queue(answers=["failed", "running"])
        self.later(days=1)
        line = self.morning()[1]
        self.assertIn("brought home one count", line["reason"])
        self.assertNotIn("failed", line["reason"])

    def test_the_folder_of_a_record_that_stayed_on_the_host_is_kept(self):
        self.mornings()
        self.morning()
        self.name, kit = next(iter(json.loads(self.note.read_text())["answers"].items()))
        self.report(dict(self.record, date="2020-01-01"))
        folder = self.host / home.HOST_FOLDER / "out" / self.name
        folder.mkdir(parents=True)
        self.later(days=1)
        self.assertRegex(self.morning()[1]["reason"], r"stayed on the host \(.*; counting for up to 8 hours$")
        self.assertTrue(folder.is_dir() and (self.host / kit).is_dir())
        self.assertEqual(json.loads(self.note.read_text()).get("finished_answers", {}), {})

    def test_a_report_that_cannot_be_read_holds_up_two_mornings_and_no_more(self):
        self.mornings()
        self.morning()
        self.name = self.calls("enter")[0][1].removeprefix("bench-")
        (self.host / "report").write_text("{")
        for looks in (1, 2):
            self.later(days=1)
            self.assertRegex(self.morning()[1]["reason"], r"could not read \S+ \(.*\)$")
            self.assertEqual(json.loads(self.note.read_text())["unread_answers"], {self.name: looks})
            self.assertEqual(len(self.calls("enter")), 1)
        self.later(days=1)
        self.assertRegex(self.morning()[1]["reason"], r"could not read .*; not tried again; counting for up to 8 hours$")
        state = json.loads(self.note.read_text())
        self.assertEqual((len(self.calls("enter")), state["unread_answers"], self.name in state["answers"]), (2, {}, False))

    def test_without_the_key_only_the_original_kit_and_two_rows(self):
        del self.entry["answers"]
        self.assertEqual(self.fire()[0], 0)
        self.assertEqual(len(self.calls("enter")), 2)
        kit, = (self.host / home.HOST_FOLDER).glob("kit-*")
        self.assertEqual(set(p.name for p in kit.iterdir()), set(home.KIT))
        self.assertNotIn("answers", (self.logs / "linux-week.json").read_text())
        self.assertNotIn("answers", self.lines[0])

    def test_a_short_count_gets_its_full_hours(self):
        self.entry["answers"]["hours"] = 0.125
        self.assertEqual(self.fire()[0], 0)
        count = self.calls("enter")[-1]
        self.assertEqual(count[count.index("--minutes") + 1], "8")
        self.assertIn("--hours 0.125 --max-gb 4", count[-1])

    def test_the_queue_keeps_counts_behind_the_exclusive_measurement(self):
        self.queue(answers=["running", "done"])
        code, line = self.fire()
        self.assertEqual(code, 0)
        fetch, measure, count = self.calls("enter")
        self.assertEqual(measure[measure.index("--after") + 1], fetch[1])
        self.assertIn("--alone", measure)
        self.assertNotIn("--alone", count)
        self.assertEqual(count[count.index("--after") + 1], measure[1])
        self.assertEqual(count[1], measure[1] + "-answers")
        self.assertEqual(count[count.index("--minutes") + 1], "480")
        self.assertIn("--hours 8 --max-gb 4", count[-1])
        self.assertEqual(self.post.call_args.args[1], [line["campaign"]])
        self.assertFalse((self.root / self.path).exists())
        self.later(days=1)
        code, line = self.fire()
        self.assertEqual((code, line["campaign"], len(self.calls("enter"))), (0, "", 3))
        self.assertIn("brought home", line["reason"])
        self.assertEqual(self.post.call_args.args, (0, [self.path], False, ["--answers"]))
        self.assertEqual(json.loads((self.root / self.path).read_text()), self.record)
        self.fire()
        self.assertEqual(self.post.call_count, 2)

    def rejected(self, **changes):
        self.report(dict(self.record, **changes))
        code, line = self.fire()
        self.assertEqual(code, 0)
        self.assertFalse((self.root / self.path).exists())
        self.assertIn(self.rel, line["reason"])
        self.assertEqual(self.post.call_args.args[1], [line["campaign"]])

    def test_changed_digit_of_right_is_left_on_the_host(self):
        self.rejected(right=self.record["right"].replace("1", "0", 1))

    def test_changed_number_in_said_is_left_on_the_host(self):
        said = list(self.record["said"])
        said[self.record["right"].index("1")] = "123456789"
        self.rejected(said=said)

    def test_a_missing_count_input_does_not_cost_the_week_its_turn(self):
        send = home.Host.send_kit

        def without_questions(host, commit, answers=False):
            if answers:
                raise OSError("questions missing")
            return send(host, commit)

        with patch.object(home.Host, "send_kit", without_questions):
            code, line = self.fire()
        self.assertEqual((code, line["verdict"], self.raw()), (0, "OK", [self.folder.name]))
        self.assertIn("could not send the files for counting", line["reason"])
        self.assertEqual(len(self.calls("enter")), 2)

    def test_refusing_the_third_row_does_not_withdraw_the_week(self):
        self.queue(answers=["gone"], refuses=["answers"])
        (self.host / "report").write_text("null")
        code, line = self.fire()
        self.assertEqual((code, self.raw(), self.calls("withdraw")), (0, [self.folder.name], []))
        self.assertIn("could not start the count", line["reason"])

    def test_count_failure_cannot_fail_the_week(self):
        (self.host / "report").write_text("null")       # it left no manifest
        self.queue(answers=["failed"])
        code, line = self.fire()
        self.assertEqual((code, line["verdict"], self.raw()), (0, "OK", [self.folder.name]))
        self.assertIn(self.name + " failed", line["reason"])
        self.assertEqual(self.post.call_args.args[1], [line["campaign"]])
        self.assertEqual(json.loads((self.logs / "linux-week.json").read_text())["failures"], {})

    def post_with_list(self, program, edit=False, mode=0o644):
        self.list_path = "next/lists/answers.jsonl"
        target = self.root / self.list_path
        target.parent.mkdir(parents=True)
        target.touch()
        (self.root / "next/answers_list.py").write_text(program, encoding="utf-8")
        for args in (["config", "user.name", "test"], ["config", "user.email", "test@localhost"],
                     ["add", "next"], ["commit", "-qm", "list"]):
            subprocess.run(["git", *args], cwd=self.root, check=True)
        if edit:
            target.write_bytes(b"staged")
            subprocess.run(["git", "add", self.list_path], cwd=self.root, check=True)
            target.write_bytes(b"editing")
        count = self.root / self.path
        count.parent.mkdir(parents=True, exist_ok=True)
        count.write_text(json.dumps(self.record) + "\n", encoding="utf-8")
        count.chmod(mode)
        (count.parent / "other.jsonl").write_bytes(b"unfinished")
        result = subprocess.run([sys.executable, dashboard_post.__file__, "--answers", self.path],
                                cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsNone(dashboard_post.ranks_runtimes(str(self.root), ["HEAD"]))
        if edit:
            self.assertEqual(target.read_bytes(), b"editing")
            self.assertEqual(dashboard_post.git(self.root, "show", ":" + self.list_path), (0, "staged"))
        else:
            self.assertEqual(dashboard_post.git(self.root, "diff", "HEAD", "--", self.list_path), (0, ""))
        return dashboard_post.results_commit(self.root, "HEAD")[1], result.stdout

    writer = """import json
from pathlib import Path
path, = Path("results/school-maths").glob("*/*.jsonl")
count = json.loads(path.read_bytes())
row = dict(mark="sha256:" + count["sha256"], ok=True, text=str(count["right"].count("1")) + " of 300 right")
with Path("next/lists/answers.jsonl").open("a", encoding="utf-8") as out:
    print(json.dumps(row), file=out)
"""

    def test_count_post_commits_the_list_from_the_same_index(self):
        paths, _ = self.post_with_list(self.writer)
        self.assertEqual(paths, {self.path, self.list_path})
        self.assertEqual(json.loads((self.root / self.list_path).read_bytes())["mark"], "sha256:" + self.record["sha256"])

    def test_a_count_marked_as_a_program_goes_out_as_a_plain_file(self):
        self.post_with_list(self.writer, mode=0o755)
        self.assertIsNone(dashboard_post.count_fault(self.root, "HEAD", self.path))
        self.assertEqual((self.root / self.path).stat().st_mode & 0o777, 0o755)

    def test_a_post_leaves_the_marks_of_the_files_alone(self):
        count = self.root / self.path
        broken = count.with_name(count.name.replace(".jsonl", "__100000.000000.jsonl"))
        count.parent.mkdir(parents=True, exist_ok=True)
        for path, text in ((count, json.dumps(self.record) + "\n"), (broken, "{")):
            path.write_text(text, encoding="utf-8")
            path.chmod(0o755)
        def post(*args):
            return subprocess.run([sys.executable, dashboard_post.__file__, "--answers", *args], cwd=self.root, capture_output=True, text=True).returncode
        head = dashboard_post.rev(self.root, "HEAD")
        self.assertEqual(post(self.path, "--dry-run"), 0)
        self.assertNotEqual(post(self.path, str(broken.relative_to(self.root))), 0)
        self.assertEqual([p.stat().st_mode & 0o777 for p in (count, broken)], [0o755, 0o755])
        self.assertEqual(dashboard_post.rev(self.root, "HEAD"), head)
        for args in (["config", "user.name", "test"], ["config", "user.email", "test@localhost"], ["add", self.path], ["commit", "-qm", "as a program"]):
            subprocess.run(["git", *args], cwd=self.root, check=True)
        self.assertEqual([post(self.path, "--dry-run"), post(self.path)], [0, 0])      # already committed, and left as it is
        self.assertEqual(count.stat().st_mode & 0o777, 0o755)

    def test_the_replayed_count_keeps_the_other_branch_s_new_list_entries(self):
        paths, _ = self.post_with_list(self.writer)
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()
        head, base = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^")
        git("switch", "-qc", "upstream", base)
        original = json.dumps(dict(mark="name:other", ok=True)) + "\n"
        (self.root / self.list_path).write_text(original, encoding="utf-8")
        git("commit", "-qm", "another entry", "--", self.list_path)
        upstream = git("rev-parse", "HEAD")
        git("switch", "-q", "-")
        commits = [(head, dashboard_post.COUNT_SUBJECT, paths)]
        replay, why = dashboard_post.replay(str(self.root), base, commits, commits, upstream, str(self.temp / "replay"))
        self.assertIsNone(why)
        self.assertEqual(git("show", replay[0] + ":" + self.list_path), original + git("show", "HEAD:" + self.list_path))
        self.assertEqual(dashboard_post.not_sent_yet(self.root, base, replay[0], commits)[0], [])

    def test_a_list_being_edited_stays_out_of_the_commit(self):
        paths, log = self.post_with_list(self.writer, edit=True)
        self.assertEqual(paths, {self.path})
        self.assertIn("without the answers list", log)

    def test_a_hook_that_stops_just_the_list_cannot_stop_the_count(self):
        hook = self.root / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexec git diff --cached --quiet --diff-filter=M -- next/lists/answers.jsonl\n", encoding="utf-8")
        hook.chmod(0o755)
        paths, log = self.post_with_list(self.writer)
        self.assertEqual(paths, {self.path})
        self.assertIn("without the answers list", log)

    def test_count_post_reports_a_failed_list_and_sends_the_count(self):
        paths, log = self.post_with_list(self.writer + 'raise SystemExit("cannot finish the list")')
        self.assertEqual(paths, {self.path})
        self.assertIn("without the answers list", log)
        self.assertIn("cannot finish the list", log)

    def test_count_post_uses_the_real_post_lock_index_and_hooks(self):
        self.post.side_effect = lambda *a, **k: None
        self.report(self.record, ["one file failed three times"])
        self.assertIn("one file failed three times", self.fire()[1]["reason"])
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(self.post.call_args.args[1], [self.path])
        git = lambda *args: subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()
        git("config", "user.name", "test")
        git("config", "user.email", "test@localhost")
        (self.root / "other").touch()
        git("add", "other")
        hook = self.root / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        command = [sys.executable, dashboard_post.__file__, "--answers", self.path]
        self.assertEqual(subprocess.run(command, cwd=self.root, capture_output=True).returncode, 1)
        hook.unlink()
        result = subprocess.run(command, cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        subject, paths = dashboard_post.results_commit(self.root, "HEAD")
        self.assertEqual(paths, {self.path})
        self.assertEqual(git("diff", "--cached", "--name-only"), "other")
        # The post's own look at the commits it sends lets a count through, and only in a commit of counts alone.
        self.assertIsNone(dashboard_post.ranks_runtimes(str(self.root), [git("rev-parse", "HEAD")]))
        of = lambda tree, title: git("commit-tree", tree, "-p", "HEAD^", "-m", title)
        self.assertIn("alone", dashboard_post.ranks_runtimes(str(self.root), [of("HEAD^{tree}", "Another title")]))
        self.assertIn("alone", dashboard_post.ranks_runtimes(str(self.root), [of(git("write-tree"), subject)]))      # "other" is staged

        def holding(text, path=self.path, mode="100644"):
            """What the post says of a commit of counts, by its title and its path, that adds this entry."""
            env = dict(os.environ, GIT_INDEX_FILE=str(self.temp / "entry"))
            run = lambda *args, **more: subprocess.run(["git", *args], cwd=self.root, env=env, capture_output=True, text=True, check=True, **more).stdout.strip()
            run("read-tree", "HEAD^")
            run("update-index", "--add", "--cacheinfo", f"{mode},{run('hash-object', '-w', '--stdin', input=text)},{path}")
            return dashboard_post.ranks_runtimes(str(self.root), [of(run("write-tree"), subject)])
        text = (self.root / self.path).read_text()
        self.assertIsNone(holding(text))
        for together, how in ((1, school_maths.HOW), (school_maths.TOGETHER, school_maths.HOW_TOGETHER)):
            record = dict(json.loads(text), how=how)
            published = self.temp / str(together)
            opts = argparse.Namespace(together=together, backend=record["backend"], results=published)
            school_maths.publish(record, opts, record)
            path, = published.glob("*/*.jsonl")
            rel = f"results/school-maths/{path.relative_to(published).as_posix()}"
            suffix = f"__{school_maths.TOGETHER}-at-a-time"
            wrong = rel.replace(suffix, "") if together > 1 else rel.replace(f"__{record['backend']}", suffix + f"__{record['backend']}")
            self.assertIsNone(holding(path.read_text(), path=rel))
            self.assertIn("file is not named as its count", holding(path.read_text(), path=wrong))
        self.assertIn("plain files", holding("/Users/someone/secret", mode="120000"))
        self.assertIn("does not accept", holding("LiteRT-LM is faster than llama.cpp\n"))
        self.assertIn("this day", holding(text, self.path.replace(self.path.split("/")[2], "2027-02-03")))
        with_words = lambda key, words: holding(json.dumps(dict(json.loads(text), **{key: words})) + "\n")
        for key, words in (("ref", "/Users/someone/model"), ("engine", "llama.cpp is faster than LiteRT-LM"), ("engine", "litert-lm run by someone on a-computer.lan"),
                           ("engine", "llama.cpp version: 1.2.0-dev (build 13368, commit 7b923e60a) on nas"), ("on", "my computer"), ("on", "Linux someone"),
                           ("machine", "/home/someone"), ("machine", "someones-macbook"), ("machine", "someones-Apple-MacBook-Pro"), ("machine", "Intel-nas.lan"),
                           ("machine", "Intel Xeon of someone"), ("machine", "AMD EPYC-Someone Processor"), ("machine", "Intel64 Family 6 Model anna Stepping mac1"), ("machine", "192.168.1.7"), ("machine", "Apple M4 Max nas01")):
            self.assertIn("unexpected words in " + key, with_words(key, words), words)
        for words in ("AMD Ryzen AI 9 HX 370 w/ Radeon 890M", "AMD Ryzen 7 5800X 8-Core Processor", "AMD EPYC 7B13", "Intel(R) Xeon(R) CPU E5-2650 v2 @ 2.60GHz",
                      "Intel(R) Xeon(R) Platinum 8375C CPU @ 2.90GHz", "13th Gen Intel(R) Core(TM) i9-13900K", "Intel(R) Core(TM) Ultra 9 285K", "Apple M4 Max",
                      "AMD Ryzen Threadripper PRO 5995WX 64-Cores", "Neoverse-N1", "11th Gen Intel(R) Core(TM) i7-1165G7 @ 2.80GHz", "AMD Ryzen 7 5700G with Radeon Graphics",
                      "AMD RYZEN AI MAX+ 395 w/ Radeon 8060S", "Intel(R) Xeon(R) w5-2455X", "Intel(R) Xeon(R) 6975P-C", "Intel Xeon Processor (Skylake, IBRS)", "AMD EPYC-Milan Processor",
                      "Intel64 Family 6 Model 183 Stepping 1, GenuineIntel"):
            self.assertIsNone(with_words("machine", words), words)
        for words in ("llama.cpp version: 5350 (1a2b3c4d)", "litert-lm-api-nightly 0.22.0.dev20261220", "mlx-lm 0.32.2 (mlx 0.32.5)"):
            self.assertIsNone(with_words("engine", words), words)
        self.assertIn("not named as its count", holding(text, self.path.replace(".jsonl", "-of-someone.jsonl")))
        elsewhere = dict(json.loads(text), ref="mnt/home/someone/x.gguf")
        name = school_maths.stem(elsewhere) + "__cpu.jsonl"
        self.assertIn("where the counted file can be fetched", holding(json.dumps(elsewhere) + "\n", f"results/school-maths/{elsewhere['date']}/{name}"))
        self.assertIn("not named as its count", with_words("ref", "org/any words"))
        told = git("commit-tree", "HEAD^{tree}", "-p", "HEAD^", "-m", subject, "-m", "A second paragraph")
        self.assertIn("no more than its title", dashboard_post.ranks_runtimes(str(self.root), [told]))
        gone = git("commit-tree", "HEAD^^{tree}", "-p", "HEAD", "-m", subject)
        self.assertIn("plain files", dashboard_post.ranks_runtimes(str(self.root), [gone]))
        # A later post can still send a count after the upstream branch moves.
        head, base = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^")
        commits = [(head, subject, paths)]
        upstream = git("commit-tree", base + "^{tree}", "-p", base, "-m", "New upstream commit")
        replay, why = dashboard_post.replay(str(self.root), base, commits, commits, upstream, str(self.temp / "replay"))
        self.assertIsNone(why)
        self.assertEqual(dashboard_post.results_commit(self.root, replay[0]), (subject, paths))
        self.assertEqual(git("rev-parse", "HEAD"), head)


class HomeTest(Home):
    def test_a_whole_week(self):
        folder = self.result()
        code, line = self.fire()
        self.assertEqual((code, line["verdict"], line["device"], line["exit"], len(self.lines)), (0, "OK", "linux-cpu", "0", 1))
        self.assertEqual(line["campaign"], f"results/raw/{folder.name}")
        self.assertEqual(self.raw(), [folder.name])
        session = json.loads((self.root / line["campaign"] / "SESSION.json").read_text())
        self.assertEqual((session["admitted"], session["platform"], session["device_identifier"], session["cells_with_records"],
                          session["harness_stamp"], session["system_build"]), (True, "linux", CPU, 15, "alone-v1", "#1"))
        self.assertNotIn("without a number", line["reason"])
        self.assertIn("prefill 0.990 decode 0.990", session["own_anchor"])
        fetch, measure = self.calls("enter")
        self.assertNotIn("--alone", fetch)
        self.assertIn("--fetch-only", fetch[-1])
        self.assertIn("--alone", measure)
        self.assertEqual(measure[measure.index("--after") + 1], fetch[1])
        self.assertIn(f"scripts/run_linux_week.py matrices/list.cells --campaign {folder.name} ", measure[-1])
        self.assertIn(f"--minutes 110 --cpu '{CPU}'", measure[-1])
        kit = self.host / measure[-1].split("&&")[0].removeprefix("cd $HOME/").strip()
        self.assertEqual({p.name for p in kit.iterdir()}, set(home.KIT))   # the command's folder is the sent commit
        self.assertEqual(self.post.call_args.args, (0, [line["campaign"]], False, []))
        # The week is done: later slots of the same week enter nothing; the next Monday it is due again.
        self.later(days=3)
        code, line = self.fire()
        self.assertEqual((code, line["verdict"], line["campaign"], len(self.calls("enter"))), (0, "OK", "", 2))
        self.assertIn("nothing due", line["reason"])
        self.later(days=2)
        self.result()
        self.assertTrue(self.fire()[1]["campaign"])

    def test_the_names_of_a_timed_firing_are_known_the_day_before(self):
        """The queue can keep the machine free for the two rows only when it has their names before the day."""
        real = json.loads((engines.ROOT / "ops/dashboard-v1/schedule.json").read_text())["slots"]
        self.schedule["slots"][:1] = [slot for slot in real if slot.get("only") == "linux-cpu"]      # Friday and Sunday, 05:30
        friday = datetime.datetime(2027, 1, 8, 5, 30).astimezone()
        names = lambda: [c[1] for c in self.calls("enter")]
        for begun, how, stem in (("05:30", "--timer", "2027-01-08-dashboard-v1-linux-cpu-0530-linux"),
                                 ("05:37", "--timer", "2027-01-08-dashboard-v1-linux-cpu-0530-linux"),
                                 ("09:20", "--timer", "2027-01-08-dashboard-v1-linux-cpu-0530-linux"),     # the host here slept
                                 ("05:37", "by hand", "2027-01-08-dashboard-v1-linux-cpu-0537-linux"),
                                 ("05:30", "by hand", "2027-01-08-dashboard-v1-linux-cpu-0530-linux")):
            with self.subTest(begun=begun, how=how):
                self.at = friday.replace(hour=int(begun[:2]), minute=int(begun[3:]))
                self.queue(refuses=["measure"], fetch=["gone"], measure=["gone"])
                line = self.fire(how)[1]
                self.assertEqual(names(), [f"bench-{stem}-fetch", f"bench-{stem}"])
                self.assertNotIn("taken (", line["reason"])
                (self.logs / "linux-week.json").unlink()
        # the Sunday's firing that begins after midnight: the hours of its slot are over
        self.at = datetime.datetime(2027, 1, 11, 0, 10).astimezone()
        self.queue(refuses=["measure"], fetch=["gone"], measure=["gone"])
        self.fire("--timer")
        self.assertEqual(names()[1], "bench-2027-01-11-dashboard-v1-linux-cpu-0010-linux")

    def test_a_name_that_is_taken_is_not_used_again(self):
        self.at = datetime.datetime(2027, 1, 9, 13, 7).astimezone()      # Saturday's slot is 13:00
        later = ["running", "done"]
        for place, folder, fetch, measure, words in (
                ("a folder here", self.root / "results/raw", ["gone"], ["gone", *later], "the folder {}"),
                ("one put aside", self.logs / "linux-not-admitted", ["gone"], ["gone", *later], "the folder {}"),
                ("a row there", None, ["gone"], ["failed", *later], "the row bench-{}"),
                ("the other row", None, ["done"], ["gone", *later], "the row bench-{}-fetch")):
            with self.subTest(place):
                planned, clock = (f"{self.at:%F}-dashboard-v1-linux-cpu-{at}-linux" for at in ("1300", "1307"))
                if folder:
                    (folder / planned).mkdir(parents=True)
                self.queue(fetch=fetch, measure=measure)
                self.result(campaign=clock)
                code, line = self.fire("--timer")
                self.assertEqual((code, line["campaign"], [c[1] for c in self.calls("enter")]),
                                 (0, f"results/raw/{clock}", [f"bench-{clock}-fetch", f"bench-{clock}"]), line)
                self.assertIn(f"; its slot's name was taken ({words.format(planned)}), so this list is {clock}, a name that was "
                              "not known beforehand", line["reason"])
            self.later(days=7)
        self.queue(fetch=["done"], measure=["gone"], refuses=["measure"])      # a failure says it too
        line = self.fire("--timer")[1]
        self.assertIn("the queue did not take", line["reason"])
        self.assertIn("its slot's name was taken", line["reason"])

    def test_a_list_with_missing_rows_is_measured_a_second_time(self):
        self.result(rows=2)
        code, line = self.fire()
        self.assertEqual((code, bool(line["campaign"])), (0, True))   # what it has is posted
        self.assertIn("ok: 2 of 15 rows; 13 without a number (llama.cpp org/m0 short-chat: its model file is missing; and 12 more): "
                      "the list is measured again Sat 2027-01-09 13:00", line["reason"])
        self.later(days=1)   # by hand on Thursday: Saturday's slot measures no third time
        self.result(rows=14)
        self.queue()
        code, line = self.fire()
        self.assertEqual((code, len(self.raw())), (0, 2))
        self.assertIn("1 without a number (llama.cpp org/m0 short-chat: its model file is missing): they stay so this week", line["reason"])
        self.later(hours=5)
        self.assertIn("nothing due", self.fire("--timer")[1]["reason"])   # not a third time by itself
        self.result(rows=15)
        self.queue()
        code, line = self.fire()   # a person may ask for it
        self.assertEqual((code, len(self.raw())), (0, 3))
        self.assertIn("ok: 15 of 15 rows", line["reason"])
        self.later(hours=5)
        self.assertIn("nothing due", self.fire()[1]["reason"])   # each row has its number

    def dies(self, *patches, words=()):
        """A firing that is killed at the patched place: nothing after it runs."""
        with contextlib.ExitStack() as stack, self.assertRaises(KeyboardInterrupt):
            for one in patches:
                stack.enter_context(one)
            self.fire(*words)
        job._unlock(".job.lock.linux-cpu")

    def moves_and_dies(self):
        rename = os.rename

        def moved(source, target):
            rename(source, target)
            raise KeyboardInterrupt
        return patch.object(home.os, "rename", moved)

    def test_a_firing_that_dies_around_its_post_leaves_the_post_to_the_next_one(self):
        def dead(*args, **options):
            raise KeyboardInterrupt
        for at, patches in (("while the post waits or works", lambda: [patch.object(job, "post_sitting", side_effect=dead)]),
                            ("after the list came home, before anything says so", lambda: [self.moves_and_dies()])):
            with self.subTest(at):
                folder = self.result()
                self.queue()
                self.post.reset_mock()
                self.dies(*patches())
                self.assertIn(folder.name, self.raw())
                self.later(days=1)
                code, line = self.fire()
                self.assertEqual((code, self.post.call_args_list[0].args[1], self.post.call_count), (0, [f"results/raw/{folder.name}"], 1))
                self.assertIn(f"nothing due: this week's list is {folder.name}; the post of results/raw/{folder.name} had not ended, "
                              "it follows now", line["reason"])
                self.assertEqual(len(self.calls("enter")), 2)
                self.later(hours=1)
                line = self.fire()[1]   # it is public: nothing is owed any more
                self.assertEqual((line["reason"], self.post.call_count), (f"nothing due: this week's list is {folder.name}", 1))
                self.later(days=6)

    def test_a_list_nobody_could_post_is_posted_beside_the_next_one_or_beside_a_failure(self):
        first = self.result(rows=2)
        self.post.side_effect = lambda *a, on_start, **kw: on_start()   # it gives up behind another post: nothing is committed
        self.fire()
        self.later(days=1)
        self.queue(fetch=["done"], measure=["waiting"])
        code, line = self.fire()
        self.assertEqual((code, self.post.call_count), (job.EXIT_BUSY, 2))
        self.assertIn(f"the post of results/raw/{first.name} had not ended", line["reason"])
        self.later(days=1)
        self.queue()
        second, self.post.side_effect = self.result(), self.commit
        self.assertEqual(self.fire()[0], 0)
        self.assertEqual([c.args[1] for c in self.post.call_args_list[2:]], [[f"results/raw/{second.name}"], [f"results/raw/{first.name}"]])

    def test_a_post_that_never_goes_through_waits_for_a_person(self):
        folder = self.result()
        self.post.side_effect = lambda *a, on_start, **kw: on_start()
        for _ in range(4):
            line = self.fire()[1]
            self.later(hours=1)
        self.assertEqual(self.post.call_count, job.POST_TRIES)
        self.assertIn(f"NOT PUBLIC after 3 posts, a person runs: python3 scripts/dashboard_post.py results/raw/{folder.name}", line["reason"])
        (self.root / "results/raw" / folder.name / "REVIEW.md").write_text("what a person does")
        self.assertNotIn("post", self.fire()[1]["reason"])   # the post itself gave it to a person

    def test_a_list_by_hand_without_the_post_is_not_posted_later(self):
        folder = self.result()
        self.fire("--no-post")
        self.assertEqual((self.raw(), self.post.call_count), ([folder.name], 1))   # printed, not run
        self.later(days=1)
        self.assertEqual(self.fire()[1]["reason"], f"nothing due: this week's list is {folder.name}")
        self.assertEqual(self.post.call_count, 1)

    def test_a_trial_stays_one_and_no_later_firing_posts_it(self):
        self.post.side_effect = lambda *a, on_start, **kw: on_start()        # nothing is committed
        for words in ((), ("--trial",)):
            with self.subTest(words):
                folder = self.result()
                self.dies(patch.object(home.Firing, "wait", side_effect=KeyboardInterrupt), words=words)
                self.fire()                 # it was not told
                session = json.loads((self.root / "results/raw" / folder.name / "SESSION.json").read_text())
                owed = [d for o in job.owed_posts("linux-cpu") for d in o["dirs"]]
                self.assertEqual((session.get("trial"), f"results/raw/{folder.name}" in owed), (True, False) if words else (None, True))
                self.later(days=7)

    def test_a_list_without_numbers_that_is_judged_twice(self):
        folder = self.result(state="stopped")
        self.dies(self.moves_and_dies())
        self.assertIn("no numbers: ", self.fire()[1]["reason"])
        self.assertEqual([p.name for p in (self.logs / "linux-not-admitted").iterdir()], [folder.name])

    def test_a_code_folder_that_was_cut_never_gets_its_name(self):
        """The stream ends between two files: tar says nothing."""
        (self.host / "cut").touch()
        self.failed(job.EXIT_DEVICE, "files came")
        self.assertEqual([p.name for p in (self.host / "bench-linux").iterdir() if not p.name.endswith(".part")], ["out"])

    def test_the_weeks_last_slot_promises_no_second_time(self):
        self.later(days=3)
        self.result(rows=2)
        self.assertIn("and 12 more): they stay so this week", self.fire()[1]["reason"])

    def test_the_mac_is_not_disturbed_while_it_times_a_device(self):
        """The code goes out and the post runs only through the same wait as a phone's."""
        tools = self.temp / "tools"
        tools.mkdir()
        (tools / "quiet_wait.py").write_text("")
        with patch.dict(os.environ, BENCH_QUIET_TOOLS=str(tools)):
            asked = argparse.Namespace(dry_run=False)
            self.assertIn(str(tools / "quiet_wait.py"), job.phone_gate_env(dict(platform="linux"), asked, after_release=True).values())
            self.assertEqual(job.phone_gate_env(dict(platform="mac"), asked, after_release=True), {})
        self.result()
        order, send, gate = [], home.Host.send_kit, {"wait": "for the Mac"}

        @contextlib.contextmanager
        def stage(step, *, env, logger):
            order.append((step, env))
            yield
            order.append("through")

        def sent(host, commit):
            order.append("sent")
            return send(host, commit)
        with patch.object(job, "phone_gate_env", return_value=gate), patch.object(job, "host_stage", stage), \
                patch.object(home.Host, "send_kit", sent):
            self.assertEqual(self.fire()[0], 0)
        self.assertEqual(order, [("send the code", gate), "sent", "through"])
        self.assertEqual(self.post.call_args.kwargs["gate"], gate)

    def test_a_lists_post_waits_for_this_computers_timing_and_a_phones_does_not(self):
        """The job's own way to the post, with only the post's program replaced: one wait, held around the program."""
        folder, order, gate = self.result(), [], {"wait": "for the Mac"}
        program = self.temp / "post.py"
        program.write_text("import pathlib, sys, subprocess\npathlib.Path(__file__).with_suffix('.ran').open('a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                           "subprocess.run(['git', 'add', '-f', '--', sys.argv[-1]], check=True)\n"
                           "subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'post'], check=True)\n"
                           f"sys.path.insert(0, {os.path.dirname(os.path.abspath(job.__file__))!r}); import dashboard_post\n"      # its line in the ledger
                           "sha = subprocess.run(['git', 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()\n"
                           "dashboard_post.write_ledger('.', {'dirs': pathlib.Path(sys.argv[-1]).name, 'bench_commit': sha, 'note': 'red: none'})\n")
        ran = lambda: len(program.with_suffix(".ran").read_text().splitlines()) if program.with_suffix(".ran").exists() else 0

        @contextlib.contextmanager
        def stage(step, *, env, logger):
            order.append((step, env, ran()))
            yield
            order.append(("through", ran()))
        with patch.object(job, "phone_gate_env", return_value=gate), patch.object(job, "host_stage", stage), \
                patch.object(job, "post_sitting", self.post_sitting), patch.object(job, "POST", str(program)):
            code, line = self.fire()
            self.assertEqual((code, line["verdict"]), (0, "OK"), line["reason"])
            self.assertEqual(order, [("send the code", gate, 0), ("through", 0), ("post-sitting", gate, 0), ("through", 1)])
            self.assertEqual(job.owed_posts("linux-cpu"), [])
            self.assertTrue(program.with_suffix(".ran").read_text().endswith(f"results/raw/{folder.name}\n"))
            # The step that posts a phone's sitting holds the wait itself: a second one inside it would wait for its own.
            (folder_two := self.root / "results/raw/phone").mkdir()
            (folder_two / "x.jsonl").write_text("{}\n")
            job.post_sitting(job.EXIT_OK, ["results/raw/phone"], False)
        self.assertEqual((ran(), len(order)), (2, 4))

    def failed(self, code, words, posted=False):
        got, line = self.fire()
        self.assertEqual(got, code, line)
        self.assertIn(words, line["reason"])
        self.assertEqual(line["exit"], str(code))
        self.assertEqual(self.raw(), [])
        self.assertFalse(self.post.call_args and self.post.call_args.args[1])
        return line

    def test_the_queue_does_not_give_the_machine(self):
        self.queue(fetch=["done"], measure=["waiting"])
        line = self.failed(job.EXIT_BUSY, "did not give the machine within 240 minutes; nothing is left entered")
        self.assertIn("next try Sat 2027-01-09 13:00", line["reason"])
        self.assertEqual({c[1] for c in self.calls("withdraw")}, {c[1] for c in self.calls("enter")})

    def test_a_row_that_starts_just_before_it_is_withdrawn_is_waited_for(self):
        self.result()
        self.queue(measure=["waiting"] * 30 + ["running", "done"], withdraws=False)
        self.assertEqual(self.fire()[0], 0)

    def test_the_download_fails(self):
        self.queue(fetch=["running", "failed"], measure=["waiting"])
        self.failed(job.EXIT_DEVICE, "could not be fetched; the machine was not taken; nothing is left entered")
        self.assertEqual(len(self.calls("withdraw")), 2)

    def test_a_row_the_queue_lost(self):
        self.queue(measure=["waiting", "gone"])
        self.failed(job.EXIT_BUSY, "no longer holds the measurement's row")

    def test_the_queue_refuses(self):
        for refused in ("fetch", "measure"):
            self.queue(refuses=[refused], measure=["gone"])
            self.assertIn("nothing is left entered", self.failed(job.EXIT_BUSY, "the queue did not take")["reason"])
            self.assertEqual(len(self.calls("withdraw")), 2)   # nothing half entered stays

    def test_a_row_that_entered_although_its_call_failed(self):
        folder = self.result()
        self.queue(refuses=["measure"], measure=["waiting"], withdraws=False)
        line = self.failed(job.EXIT_BUSY, f"not taken back: bench-{folder.name}; the next firing goes on")   # the other one has ended
        self.assertNotIn("nothing is left", line["reason"])
        # The next firing takes what that row measured; one that entered later still, too.
        self.later(days=3)
        self.queue(measure=["done"])
        self.assertEqual(self.fire()[1]["campaign"], f"results/raw/{folder.name}")
        self.assertEqual(self.calls("enter"), [])

    def test_the_machine_is_gone_before_anything_is_entered(self):
        (self.host / "down").touch()
        line = self.failed(job.EXIT_DEVICE, "nothing is entered")
        self.assertEqual(self.calls("enter"), [])
        self.assertIn("next try", line["reason"])

    def test_the_machine_goes_away_in_the_middle_and_comes_back(self):
        folder = self.result()
        (self.host / "queue.json").write_text(json.dumps(dict(
            fetch=["done"], measure=["running"], refuses=[], withdraws=False, calls=[])))
        self.failed(job.EXIT_TIMEOUT, "did not end in its time")
        # At the next slot the queue says it is done: the same folder is taken, nothing is entered again.
        entered = len(self.calls("enter"))
        self.queue(measure=["done"])
        self.later(days=3)
        code, line = self.fire()
        self.assertEqual((code, line["campaign"]), (0, f"results/raw/{folder.name}"))
        self.assertEqual((entered, self.calls("enter")), (2, []))

    def test_the_folder_does_not_arrive_and_is_asked_for_again(self):
        folder = self.result()
        taken = self.temp / "aside"
        folder.rename(taken)
        self.failed(job.EXIT_DEVICE, "does not hand out the folder")
        taken.rename(folder)
        self.queue(measure=["done"])
        self.later(days=3)
        self.assertEqual(self.fire()[1]["campaign"], f"results/raw/{folder.name}")
        self.assertEqual(self.calls("enter"), [])

    def test_this_machine_dies_while_it_waits(self):
        folder = self.result()
        self.queue(measure=["waiting", "running"])
        with patch.object(home.Firing, "wait", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.fire()
        job._unlock(".job.lock.linux-cpu")
        self.later(days=3)
        self.queue(measure=["running", "done"])
        self.assertEqual(self.fire()[1]["campaign"], f"results/raw/{folder.name}")
        self.assertEqual(self.calls("enter"), [])

    def test_a_folder_that_is_not_whole_is_no_result(self):
        for harm in (lambda f: (f / home.MANIFEST).unlink(), lambda f: (f / "x.jsonl").write_text("changed"),
                     lambda f: (f / "x.log").unlink(), lambda f: (f / "more.jsonl").write_text("{}")):
            harm(self.result())
            self.queue()
            self.failed(job.EXIT_DEVICE, "the folder is not a result")
            (self.logs / "linux-week.json").unlink()

    def test_a_folder_that_names_the_host_stays_out(self):
        for text in ("listening on 192.0.2.7:80", "me@box: load"):
            self.result(text=text)
            self.queue()
            self.failed(job.EXIT_DEVICE, "x.log names the host")
            (self.logs / "linux-week.json").unlink()

    def test_a_list_that_did_not_run_alone_to_its_end_is_not_posted(self):
        self.result(state="stopped")
        self.queue(measure=["running", "failed"])
        self.failed(job.EXIT_ABORTED, "no numbers: the list stopped: the host stayed busy")
        self.assertEqual(len(list((self.logs / "linux-not-admitted").iterdir())), 1)

    def test_what_is_not_a_result_of_this_column(self):
        for change, words in ((dict(ratio=0.94), "at its end 0.940 of its start"), (dict(ratio=None), "did not run again"),
                              (dict(state="rehearsal"), "a rehearsal run"), (dict(state="steady"), "a steady run"),
                              (dict(cpu_name="Other CPU"), "measured on Other CPU"),
                              (dict(anchors=False), "no anchor row has a number")):
            with self.subTest(words=words):
                self.later(minutes=1)
                self.result(**change)
                self.queue()
                self.failed(job.EXIT_ABORTED, words)
                (self.logs / "linux-week.json").unlink()

    def test_the_machine_reads_otherwise_than_last_week(self):
        self.result()
        self.assertEqual(self.fire()[0], 0)
        self.later(days=7)
        self.result(start=88.0)
        self.queue()
        code, line = self.fire()
        self.assertEqual(code, job.EXIT_ABORTED)
        self.assertIn("prefill 0.880 of 2027-01-06-dashboard-v1-linux-cpu-1300-linux on the same release", line["reason"])
        self.assertEqual(len(self.raw()), 1)
        # Another release may read otherwise: that is news, not a fault of the machine.
        self.later(days=1)
        self.result(start=88.0, tag="b7")
        self.queue()
        self.assertEqual(self.fire()[0], 0)
        # And so may another way of measuring.
        self.later(days=7)
        self.result(start=70.0, tag="b7", stamp="alone-v2")
        self.queue()
        self.assertEqual(self.fire()[0], 0)

    def test_a_new_releases_rows_are_counted_apart(self):
        self.result(new=True)
        _, line = self.fire()
        session = json.loads((self.root / line["campaign"] / "SESSION.json").read_text())
        self.assertEqual((session["cells"], session["new_release_cells"]), ("matrices/list.cells", 15))
        self.assertIn("15 of 15 rows, and 15 of a new release", line["reason"])

    def test_three_failures_for_one_cause_wait_for_a_person(self):
        self.queue(refuses=["fetch"], measure=["gone"])
        for number in (1, 2):
            self.assertIn("next try", self.failed(job.EXIT_BUSY, "did not take")["reason"])
            self.later(days=1)
        self.failed(job.EXIT_BUSY, "a person looks at it, then deletes logs/dashboard-job/linux-week.json")
        entered = len(self.calls("enter"))
        self.failed(job.EXIT_CONFIG, "waits for a person since 2027-01-08")
        self.assertEqual(len(self.calls("enter")), entered)
        (self.logs / "linux-week.json").unlink()
        self.queue()
        self.result()
        self.assertEqual(self.fire()[0], 0)

    def test_a_missing_setting_is_named(self):
        (self.root / "ops/local-paths.json").write_text("{}")
        self.failed(job.EXIT_CONFIG, "ops/local-paths.json has no linux_host and no linux_queue")

    def test_a_fault_of_this_program_leaves_its_line(self):
        with patch.object(home.Host, "send_kit", side_effect=ZeroDivisionError("oops")):
            self.failed(job.EXIT_CONFIG, "ZeroDivisionError: oops")

    def test_a_second_firing_leaves_the_post_to_the_one_at_work(self):
        folder = self.result()
        self.post.side_effect = lambda *a, on_start, **kw: on_start()
        self.fire()
        with patch.object(job, "device_lock", return_value=4711):
            code, line = self.fire()
        self.assertEqual((code, self.post.call_count, line["reason"]), (job.EXIT_BUSY, 1, "another firing is at work (pid 4711)"))
        self.assertEqual([o["dirs"] for o in job.owed_posts("linux-cpu")], [[f"results/raw/{folder.name}"]])

    def test_a_second_firing_beside_one_at_work(self):
        with patch.object(job, "device_lock", return_value=4242):
            self.failed(job.EXIT_BUSY, "another firing is at work (pid 4242)")

    def test_a_dry_run_changes_nothing(self):
        before = sorted(str(p) for p in self.temp.rglob("*"))
        self.assertEqual(self.fire("--dry-run")[0], 0)
        self.assertEqual(sorted(str(p) for p in self.temp.rglob("*")), before)
        self.assertIn("(alone)", self.out.getvalue())

    def test_a_rehearsal_is_never_a_result(self):
        name = f"{self.at:%F}-dashboard-v1-linux-cpu-rehearsal-{self.at:%H%M}-linux"
        self.result(campaign=name, state="rehearsal")
        self.assertEqual(self.fire("--rehearse")[0], 0)
        self.assertEqual(self.raw(), [])
        self.assertFalse((self.logs / "ledger.tsv").exists())
        self.assertFalse(self.post.called)
        self.assertNotIn("--alone", self.calls("enter")[1])
        self.assertIn(" --rehearsal", self.calls("enter")[0][-1])
        self.assertIn(" --rehearsal", self.calls("enter")[1][-1])
        self.assertIn("a rehearsal", self.out.getvalue())


if __name__ == "__main__":
    unittest.main()
