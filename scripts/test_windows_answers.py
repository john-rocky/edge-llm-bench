"""Small downloads, a child with a stand-in engine, and a clock without SSH."""
import contextlib
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import windows_answer_files as copies
import windows_answers as pc
import windows_count as home
from windows_answers import maths

COMMAND = pc.command
SETTINGS = json.loads(home.SCHEDULE.read_bytes())["devices"]["winpc"]["answers"]
DATA = b"model"
SHA = hashlib.sha256(DATA).hexdigest()
CUDA = """llama_prepare_model_devices: using device CUDA0 (NVIDIA GPU)
load_tensors:        CUDA0 model buffer size =   512.00 MiB
load_tensors: offloaded 29/29 layers to GPU"""


def busy(number=32):
    exc = PermissionError("file in use")
    exc.winerror = number
    return exc


def file():
    return dict(runtime="llama.cpp", repo="org/test", revision="1" * 40, sha256=SHA,
                ref="org/test/test.gguf", bytes=len(DATA), shards=1, file="test.gguf",
                model="Finch", owner="windows")


def result(f):
    rows = [dict(day="2026-12-01", text="#### " + n, full=False) for _, n in maths.questions(300)]
    key = dict(sha256=SHA, backend="gpu", machine="AMD Ryzen 9", on="Windows", context=4096,
               runtime=f["runtime"], engine=SETTINGS["versions"][f["runtime"]], how=maths.HOW,
               prompt=maths.PROMPT, token_limit=maths.LIMIT)
    return maths.record(f, key, rows, [n for _, n in maths.questions(300)])


# Run the real one-file path with a tiny model and save every reply normally.
ENGINE = """
from pathlib import Path
import os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import windows_answer_child as child
child.guard()
child.guard = lambda: None
import answers
answers.installed = lambda rt: "stand-in"
answers.maths.engine = lambda *a: sys.argv[3]
answers.maths.computer = lambda: ("Windows", "AMD Ryzen 9")
def ask(path, args, pairs, limit, context, save):
    args.loading()
    if Path("low").exists():
        Path("low").unlink()
        raise RuntimeError("CUDA out of memory")
    if not Path("before").exists():
        print("load_tensors: offloaded 0/29 layers to GPU" if Path("cpu").exists() else sys.argv[4], flush=True)
        args.loaded()
    for i, (prompt, _) in enumerate(pairs, 1):
        answer = gold[prompt]
        save(dict(text="#### " + answer, full=False))
        with open("asked", "a") as out:
            print(answer, file=out)
        if Path("busy").exists():
            raise PermissionError("busy after the append")
        if Path("interrupt").exists() and i == int(Path("interrupt").read_text() or "1"):
            subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1); open('orphan','w').close()"])
            Path("hold").touch()
            time.sleep(60)
gold = dict(answers.maths.questions(300))
answers.maths.ASK["llama.cpp"] = ask
sys.exit(child.main("ask", Path(sys.argv[2])))
"""


def fake(action, plan, distro, private):
    if action == "version":
        rt = json.loads(plan.read_bytes())["file"]["runtime"]
        maths.write(plan.with_suffix(".version"), SETTINGS["versions"][rt])
    if action == "memory":
        return [sys.executable, "-c", "print('MemAvailable: 4 kB')"]
    if action != "ask":
        return [sys.executable, "-c", "pass"]
    return [sys.executable, "-B", "-c", ENGINE, str(pc.CHILD.parent), str(plan), SETTINGS["versions"]["llama.cpp"], CUDA]


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.f = file()
        self.job = dict(files=[self.f], settings=SETTINGS, start=time.time() - 3, until=time.time() + 60,
                        hold=str(self.work / "hold"))
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.use = self.stack.enter_context
        self.use(patch.object(pc, "POLL", .035))
        self.use(patch.object(pc, "card", return_value=0))
        self.use(patch.object(maths, "computer", return_value=("Windows", "AMD Ryzen 9")))
        self.use(patch.object(pc.windows_pc, "memory", return_value=(16 * pc.GIB, 8 * pc.GIB)))
        self.use(patch.object(pc.shutil, "disk_usage", return_value=SimpleNamespace(free=100 * pc.GIB)))
        self.use(patch.object(pc, "command", side_effect=fake))
        self.use(patch.object(maths, "known_files", return_value={SHA}))
        self.use(patch.object(maths, "known_names", return_value={self.f["ref"]}))
        self.use(patch.object(copies.answers.model_files, "weight_files",
                              return_value=(self.f["revision"], {"test.gguf": {"size": 5}}, {"test.gguf": {"size": 5}})))
        self.use(patch.object(copies.answers.model_bits, "open_hub", side_effect=lambda url: io.BytesIO(DATA)))

    def queue(self):
        queue = pc.Queue(self.work, self.job)
        def download(f):
            child = pc.Queue.download(queue, f)
            plan = queue.children[child]
            folder = self.work / json.loads(plan.read_bytes())["folder"]
            copies.fetch(f, folder, folder.with_suffix(".json"), 0, 100)
            return child
        queue.download = download
        return queue


class Local(Fixture):
    def test_litert_waits_after_the_first_reply(self):
        import windows_answer_child as child
        lite, events = MagicMock(), []
        check = maths.answer_check
        args = SimpleNamespace(backend="gpu", loading=lambda: events.append("loading"),
                               loaded=lambda: events.append("ready"))
        with patch.dict(sys.modules, litert_lm=lite), patch.object(check, "litert_version"), \
                patch.object(check, "reply_tokens", return_value=1):
            child.bindings("litert-lm", ask=True)
            lite.set_min_log_severity.assert_called_once_with(lite.LogSeverity.VERBOSE)
            check.ask_litert(self.work, args, [("one", ""), ("two", "")], receive=lambda r: events.append("reply"))
        self.assertEqual(events, ["loading", "reply", "ready", "reply"])

    def test_unlisted_litert_without_pread_or_caches(self):
        context = maths.litertlm_context
        path = self.work / "model.litertlm"
        path.write_bytes(b"headTFL3")
        def sections(src):
            self.assertEqual(src.read(4, 4), b"TFL3")
            self.assertEqual(src.read(0, 4), b"head")
            with self.assertRaises(ValueError):
                src.read(7, 2)
            return [dict(kind=0, begin=0, end=8, items={"model_type": "prefill_decode"})]
        decode = dict(key="decode", inputs={"mask": dict(shape=[256], open=[])})
        with patch.object(context.mb, "os", SimpleNamespace(fstat=os.fstat)), patch.object(context, "listed", return_value={}), \
                patch.object(context.mb, "litertlm_sections", sections), patch.object(context, "signatures", return_value=[decode]):
            self.assertEqual(maths.room(dict(self.f, runtime="litert-lm"), path), 256)
        lite = MagicMock()
        args = SimpleNamespace(backend="gpu", cache_dir=":nocache")
        with patch.dict(sys.modules, litert_lm=lite), patch.object(maths.answer_check, "litert_version"):
            maths.answer_check.ask_litert(path, args, [])
            self.assertEqual(lite.Engine.call_args.kwargs["cache_dir"], ":nocache")

    def test_probe_calls_bindings_and_separates_mismatch_from_load_failure(self):
        import windows_answer_child as child
        plan = self.work / "check.job"
        maths.write(plan, dict(file=dict(self.f, runtime="litert-lm"), version="expected"))
        lite, core = MagicMock(), MagicMock()
        lite.set_min_log_severity.side_effect = OSError("library missing")
        with patch.object(child, "guard"), patch.object(copies.answers, "installed", return_value=True), \
                patch.object(maths, "engine", side_effect=["other", "expected"]), contextlib.redirect_stderr(io.StringIO()), \
                patch.dict(sys.modules, litert_lm=lite, mlx=SimpleNamespace(core=core), mlx_lm=Mock(), **{"mlx.core": core}):
            self.assertEqual(child.main("version", plan), 0)
            self.assertEqual(json.loads(plan.with_suffix(".version").read_bytes()), "other")
            self.assertEqual(child.main("version", plan), copies.LOAD)
            lite.set_min_log_severity.assert_called_once()
            child.bindings("mlx-swift")
            core.eval.assert_called_once()

    def test_failed_allocation_and_file_read_are_resource_problems(self):
        compare = copies.answers.compare
        (self.work / self.f["file"]).write_bytes(DATA)
        for error in (errno.ENOMEM, errno.ENOSPC, errno.EIO):
            exc = OSError(error, "read failed")
            with patch.object(maths.answer_check, "content_key", side_effect=exc):
                self.assertFalse(compare.verified_source(self.f, self.work))
                with self.assertRaises(OSError):
                    compare.verified_source(self.f, self.work, raise_io=True)
                self.assertEqual(copies.problem(exc), copies.LOW)
        for line in ("CUDA error: out of memory", "cudaMalloc failed", "failed to allocate CUDA0 buffer",
                     "VK_ERROR_OUT_OF_DEVICE_MEMORY", "std::bad_alloc"):
            self.assertEqual(copies.problem(line), copies.LOW)

    def test_stalled_download_waits_for_next_call(self):
        def hung(action, *args):
            if action == "fetch":
                return [sys.executable, "-c", "import sys; sys.stdin.read()"]
            return fake(action, *args)
        self.use(patch.object(pc, "command", side_effect=hung))
        self.assertEqual(pc.DOWNLOAD_STALL, 120)
        self.use(patch.object(pc, "DOWNLOAD_STALL", .15))
        q = pc.Queue(self.work, self.job)
        self.assertIn("1 waiting (download stalled)", q.run())
        self.assertEqual([call.args[0] for call in pc.command.call_args_list], ["version", "fetch"])
        self.assertFalse(q.children)
        self.assertFalse(q.history.attempts(self.f, q.version(self.f)))

    def test_job_and_options_both_bind_and_paths_round_trip(self):
        job = self.work / "job"
        work = self.work / "inner/../run"
        def call(*args):
            maths.write(job, self.job)
            with patch.object(sys, "argv", ["worker", str(work), *args]), contextlib.redirect_stdout(io.StringIO()) as out:
                pc.main()
            return json.loads(out.getvalue())

        for field in ("hold", "busy_file", "active_dir"):
            option = "--" + field.replace("_", "-")
            clear = "empty" if field == "active_dir" else "clear"
            if field == "active_dir":
                (self.work / clear).mkdir()
            for first, second in (("set", clear), (clear, "set")):
                place = self.work / "set"
                if field == "active_dir":
                    place.mkdir()
                    (place / "active").touch()
                else:
                    place.touch()
                self.job[field] = str(self.work / first)
                report = call("--job", str(job), option, str(self.work / second))
                self.assertEqual(report["stopped"], "active folder" if field == "active_dir" else field)
                self.assertEqual(report["completed"], 0)
                if place.is_dir():
                    (place / "active").unlink()
                    place.rmdir()
                else:
                    place.unlink()
        pc.command.assert_not_called()
        record = result(self.f)
        name = record["date"] + "/" + maths.stem(record) + "__gpu.jsonl"
        maths.write(self.work / "run/records" / name, record)
        self.assertEqual(call("--job", str(job)), dict(already=1, completed=0, stopped="", notes=[]))
        self.assertEqual(call("--read")["records"], {name: maths.line(record)})
        self.assertEqual(call("--read", "--hold", str(job)), dict(stopped="hold"))

    def test_retry_uses_the_same_complete_file_and_never_replays_a_reply(self):
        path = self.work / "replies"
        replace, seen = os.replace, []
        def scan(temp, destination):
            seen.append((temp, Path(temp).read_bytes()))
            if len(seen) == 1:
                raise busy()
            replace(temp, destination)
        with patch.object(os, "replace", scan):
            maths.save_reply(path, {}, {"n": 1}, True)
        self.assertEqual(seen, [seen[0]] * 2)
        self.assertEqual(seen[0][1], path.read_bytes())
        original = Path.open
        tries = []
        def append(file, *args, **kwargs):
            tries.append(file)
            if len(tries) == 1:
                raise busy(5)
            return original(file, *args, **kwargs)
        with patch.object(Path, "open", append):
            maths.save_reply(path, {}, {"n": 2}, False)
        self.assertEqual(list(map(json.loads, path.read_bytes().splitlines())), [{}, {"n": 1}, {"n": 2}])

    def test_rename_and_delete_retry_and_old_mark_survives(self):
        q = self.queue()
        history = q.history
        key = history.key(self.f)
        folder = history.begin(self.f)
        original = Path.rename
        def rename(part, target):
            self.assertEqual(part.read_bytes(), DATA)
            if rename_mock.call_count == 1:
                raise busy(33)
            return original(part, target)
        with patch.object(Path, "rename", autospec=True, side_effect=rename) as rename_mock:
            copies.fetch(self.f, folder, folder.with_suffix(".json"), 0, 100)
        self.assertEqual(rename_mock.call_count, 2)
        self.assertEqual(copies.answers.model_bits.open_hub.call_count, 1)
        with self.assertRaises(FileExistsError):
            history.begin(self.f)
        with patch.object(Path, "unlink", side_effect=busy()) as delete, patch.object(time, "sleep") as pause:
            history.remove(key)
            self.assertGreater(delete.call_count, 2)
            self.assertGreaterEqual(sum(c.args[0] for c in pause.call_args_list), 2)
        pc.command.assert_not_called()
        self.assertEqual(self.queue().history.cleanup[0]["folder"], folder.name)
        self.assertTrue(q.ready(self.f))
        self.job["files"] = []
        self.queue().run()
        self.assertFalse(folder.exists())
        self.assertFalse(self.queue().history.cleanup)

    def test_journal_failure_closes_and_removes_only_the_new_empty_part(self):
        history = self.queue().history
        key = history.key(self.f)
        folder = history.begin(self.f)
        journal = folder.with_suffix(".json")
        part = folder / "test.gguf.part"
        with patch.object(os, "replace", side_effect=busy()) as replace, patch.object(time, "sleep"):
            with self.assertRaises(PermissionError):
                copies.fetch(self.f, folder, journal, 0, 100)
            self.assertGreater(replace.call_count, 1)
            self.assertFalse(part.exists())
            with patch.object(Path, "unlink", side_effect=busy()), self.assertRaises(PermissionError):
                copies.fetch(self.f, folder, journal, 0, 100)
        copies.answers.model_bits.open_hub.assert_not_called()
        self.assertEqual(part.read_bytes(), b"")
        history.remove(key)
        self.assertNotIn(key, self.queue().history.fetched)
        self.assertTrue(self.queue().ready(self.f))
        self.assertTrue(part.exists())
        part.unlink()
        self.job["files"] = []
        self.queue().run()
        self.assertFalse(folder.exists())

    def test_installed_record_is_finished_even_if_cleanup_stops(self):
        q = self.queue()
        other = dict(self.f, sha256="d" * 64)
        q.known.add(other["sha256"])
        self.job["files"].append(other)
        with patch.object(q.history, "write", side_effect=busy()):
            self.assertEqual(q.run(), ["1 waiting (file busy)"])
        self.assertEqual((q.completed, q.stopped), (1, "file busy"))
        self.assertEqual(len(pc.export(self.work)["records"]), 1)

    def test_busy_manifest_and_hold_during_retry(self):
        self.job["files"] = []
        with patch.object(os, "replace", side_effect=busy(5)), patch.object(time, "sleep") as sleep:
            q = self.queue()
            q.run()
            self.assertEqual(q.stopped, "file busy")
            sleep.side_effect = lambda _: Path(self.job["hold"]).touch()
            q = self.queue()
            q.run()
            self.assertEqual(q.stopped, "hold")
            self.assertFalse(q.history.failures)

    def test_busy_after_a_saved_reply_resumes_once(self):
        busy_file = self.work / "busy"
        busy_file.touch()
        q = self.queue()
        self.assertIn("1 waiting (file busy)", q.run())
        self.assertFalse(q.history.attempts(self.f, q.version(self.f)))
        busy_file.unlink()
        q = self.queue()
        q.run()
        self.assertEqual(q.completed, 1)
        self.assertEqual((self.work / "asked").read_text().splitlines(), [n for _, n in maths.questions(300)])

    def test_device_buffer_and_all_layers_belong_to_this_server(self):
        used = lambda text: pc.on_card("llama.cpp", text)
        data = maths.ROOT / "next/testdata"
        device, buffer, layers = CUDA.splitlines()
        real = (data / "llama-gpu.txt").read_text().splitlines()[2]
        self.assertIs(used(CUDA), True)
        self.assertIs(used("\r\n".join([device, real, layers])), True)
        for partial in ("", real, device + "\n" + layers, buffer + "\n" + layers, CUDA.replace("512.00", "0.00"),
                        (data / "llama-cpu.txt").read_text()):
            self.assertIsNone(used(partial))
        for bad in (layers.replace("29/29", "0/29"), CUDA.replace("29/29", "27/29"), CUDA.replace("29/29", "0/0"),
                    CUDA + "\nload_tensors: offloaded 0/29 layers to GPU", CUDA + "\n" + device.replace("CUDA0", "CUDA1"),
                    CUDA + "\noffloaded 28/29 layers to GPU", CUDA.replace("CUDA0", "Vulkan0")):
            self.assertIs(used(bad), False)
        gpu = (data / "litert-gpu.txt").read_text()
        cpu = (data / "litert-cpu.txt").read_text()
        self.assertIs(pc.on_card("litert-lm", gpu), True)
        self.assertIs(pc.on_card("litert-lm", gpu.replace("LITERT_CL", "LITERT_WEBGPU")), True)
        self.assertIs(pc.on_card("litert-lm", gpu + "\n" + cpu), False)
        self.assertIs(pc.on_card("litert-lm", gpu + "\nSelected adapter: Intel(R) Graphics"), False)
        self.assertIsNone(pc.on_card("litert-lm", gpu.replace("decode", "decode_embedder")))
        self.assertTrue(pc.on_card("litert-lm", "INFO: Selected adapter: NVIDIA GPU, vendor=nvidia"))
        self.assertFalse(pc.on_card("litert-lm", "Selected adapter: Intel(R) Graphics"))
        self.assertFalse(pc.on_card("litert-lm", "Choose backend: cpu"))
        self.assertFalse(pc.on_card("litert-lm", "executor_settings: backend: CPU"))
        self.assertFalse(pc.on_card("mlx-swift", "MLX device: cpu"))
        self.assertTrue(pc.on_card("mlx-swift", "MLX device: gpu"))
        for program in ("mlx-swift", "litert-lm"):
            self.assertIsNone(pc.on_card(program, ""))

    def test_only_a_silent_package_can_use_the_memory_rise(self):
        plan = self.work / "ask.job"
        log = plan.with_suffix(".log")
        log.touch()
        pc.card.return_value = 100
        self.assertIsNone(pc.gpu_ready(self.f, plan, 0))
        pc.card.assert_not_called()
        for program, message in (("litert-lm", "Selected adapter: Intel(R) Graphics"), ("mlx-swift", "MLX device: cpu")):
            f = dict(self.f, runtime=program)
            log.write_text(message)
            self.assertFalse(pc.gpu_ready(f, plan, 0))
            log.write_text("")
            self.assertIsNone(pc.gpu_ready(f, plan, 100))
            self.assertTrue(pc.gpu_ready(f, plan, 0))

    def test_reads_that_end_in_the_middle_of_a_device_name(self):
        for program, line in (("litert-lm", "INFO: Selected adapter: NVIDIA GPU"), ("litert-lm", "Choose backend: gpu"),
                              ("litert-lm", "executor_settings: backend: GPU"), ("mlx-swift", "MLX device: gpu")):
            for length in range(len(line)):
                self.assertIsNot(pc.on_card(program, line[:length]), False, line[:length])
            self.assertIs(pc.on_card(program, line), True)

    def test_ready_server_log_can_grow_until_the_deadline(self):
        q, child = self.queue(), Mock()
        plan = self.work / "ask.job"
        q.children[child] = plan
        child.poll.return_value = None
        log, resume = plan.with_suffix(".log"), self.work / "resume"
        (self.work / "ready").touch()
        loading = self.work / "loading"
        loading.touch()
        log.write_text(CUDA.splitlines()[0])
        def pause():
            if (self.work / "confirmed").exists():
                child.poll.return_value = 0
            else:
                self.assertFalse(resume.exists())
                log.write_text(CUDA)
        q.pause = Mock(side_effect=pause)
        args = child, self.f, None, self.work / "replies.work", 0, resume
        self.assertEqual(q.watch(*args), ("", True))
        self.assertEqual(q.pause.call_count, 2)
        pc.card.assert_not_called()
        log.write_text("")
        os.utime(loading, (0, 0))
        q.children[child] = plan
        child.poll.return_value = None
        with patch.object(q, "end"), patch.object(q, "pause", side_effect=AssertionError):
            self.assertEqual(q.watch(*args), ("GPU use not confirmed", False))

    def test_server_waits_at_health_before_the_only_question(self):
        check = maths.answer_check
        server = Mock()
        server.poll.return_value = None
        events = []
        def loaded():
            server.terminate.assert_not_called()
            events.append("confirmed")
        args = SimpleNamespace(loading=lambda: events.append("loading"), loaded=loaded,
                               engine="version", llama_server="server", threads=4, backend="gpu")
        def start(command, **kw):
            events.append("server")
            self.assertIn("-lv", command)
            self.assertIs(kw["stdout"], sys.stdout)
            self.assertEqual(kw["stderr"], subprocess.STDOUT)
            return server
        def open_url(request, timeout):
            if isinstance(request, str):
                events.append("health")
                reply = io.BytesIO()
                reply.status = 200
                return reply
            events.append("question")
            return io.BytesIO(b'{"choices":[{"message":{"content":"1"},"finish_reason":"stop"}],"usage":{"completion_tokens":1}}')
        with patch.object(subprocess, "Popen", side_effect=start), patch.object(check.urllib.request, "urlopen", open_url), \
                patch.object(check.socket, "socket") as sock:
            sock.return_value.__enter__.return_value.getsockname.return_value = ("localhost", 1234)
            check.ask_llama(self.work, args, [("question", "")])
        self.assertEqual(events, ["loading", "server", "health", "confirmed", "question"])
        server.terminate.assert_called_once()

    def test_card_tool_before_download(self):
        pc.card.return_value = None
        q = self.queue()
        with patch.object(q, "download", side_effect=AssertionError):
            q.run()
        self.assertEqual(q.stopped, "cannot read GPU memory")

    def test_worker_starts_without_unix_modules(self):
        run = """import sys
sys.modules.update(resource=None, pwd=None, grp=None, termios=None)
sys.path.insert(0, sys.argv.pop(1))
import windows_answers
windows_answers.main()
"""
        out = subprocess.check_output([sys.executable, "-B", "-c", run, str(pc.CHILD.parent),
                                       str(self.work), "--read"])
        self.assertIsNone(json.loads(out))

    def test_stop_before_gpu_keeps_replies_aside(self):
        (self.work / "before").touch()
        flag = self.work / "interrupt"
        flag.touch()
        q = self.queue()
        q.run()
        self.assertEqual(q.stopped, "hold")
        self.assertFalse(q.children)
        progress, = self.work.glob("replies-*/*.work")
        self.assertEqual(len(progress.read_bytes().splitlines()), 2)
        flag.unlink()
        (self.work / "before").unlink()
        (self.work / "hold").unlink()
        q = self.queue()
        q.run()
        self.assertEqual(len((self.work / "asked").read_bytes().splitlines()), 301)
        self.assertEqual(len(progress.read_bytes().splitlines()), 2)
        self.assertFalse((self.work / "orphan").exists())
        report = pc.linux.export(q.results)
        self.assertEqual(len(report["records"]), 1, (report, [p.read_bytes() for p in self.work.glob("*.log")]))
        self.assertNotIn(".work", json.dumps(report))
        self.assertEqual(json.loads(next(iter(report["records"].values())))["right"], "1" * 300)
        q = self.queue()
        q.run()
        self.assertEqual((q.completed, q.already), (0, 1))
        self.assertEqual(len((self.work / "asked").read_bytes().splitlines()), 301)

    def test_verified_start_resumes_but_each_launch_needs_the_card(self):
        flag = self.work / "interrupt"
        flag.write_text("299")
        q = self.queue()
        q.run()
        self.assertEqual(q.stopped, "hold")
        (self.work / "hold").unlink()
        flag.unlink()
        (self.work / "cpu").touch()
        resume, = self.work.glob("resume-*")
        original = resume.read_bytes()
        with patch.object(pc, "card", side_effect=[0] + [10**10] * 100):
            self.assertIn("1 waiting (GPU use not confirmed)", self.queue().run())
        self.assertEqual(resume.read_bytes(), original)
        self.assertFalse(pc.export(self.work)["records"])
        self.assertEqual(len((self.work / "asked").read_bytes().splitlines()), 299)
        (self.work / "cpu").unlink()
        self.queue().run()
        self.assertEqual(len((self.work / "asked").read_bytes().splitlines()), 300)
        self.assertEqual(len(pc.export(self.work)["records"]), 1)

    def test_replies_saved_before_the_version_was_in_the_name_go_on(self):
        flag = self.work / "interrupt"
        flag.write_text("299")
        self.queue().run()
        progress, = self.work.glob("replies-*/*.work")
        name, _ = progress.stem.rsplit("__", 1)
        progress.rename(progress.with_name(name + ".work"))
        (self.work / "hold").unlink()
        flag.unlink()
        self.queue().run()
        self.assertEqual(len((self.work / "asked").read_bytes().splitlines()), 300)
        self.assertEqual(len(pc.export(self.work)["records"]), 1)

    def test_old_proofs_leave_their_replies_aside(self):
        flag = self.work / "busy"
        flag.touch()
        self.queue().run()
        resume, = self.work.glob("resume-*")
        pointer = json.loads(resume.read_bytes())
        self.assertEqual(pointer["proof"], pc.PROOF)
        old, = (self.work / pointer["replies"]).glob("*.work")
        maths.write(resume, pointer["replies"])
        self.queue().run()
        self.assertEqual((self.work / "asked").read_text().splitlines(), [maths.questions(1)[0][1]] * 2)
        flag.unlink()
        # A full set under the wrong proof must not go straight to scoring.
        with old.open("a") as out:
            for _, number in maths.questions(300)[1:]:
                print(json.dumps(dict(day="2026-12-01", text="#### " + number, full=False, seconds=1)), file=out)
        original = old.read_bytes()
        maths.write(resume, dict(pointer, proof=pc.PROOF - 1))
        self.assertEqual(self.queue().run(), [])
        self.assertEqual(len((self.work / "asked").read_bytes().splitlines()), 302)
        self.assertEqual(old.read_bytes(), original)

    def stall(self):
        def command(action, plan, *args):
            if action != "ask":
                return fake(action, plan, *args)
            loading = self.work / json.loads(plan.read_bytes())["replies"] / "loading"
            return [sys.executable, "-c", "import sys; open(sys.argv[1], 'w').close(); sys.stdin.read()", str(loading)]
        self.use(patch.object(pc, "command", side_effect=command))

    def test_stop_signals_both_before_wait_and_allows_for_linux(self):
        q = self.queue()
        events, now = [], [10.]
        def child(name):
            c = Mock()
            c.stdin.close.side_effect = lambda: events.append("close " + name)
            c.poll.side_effect = [None, 0, 0]
            def wait(timeout):
                events.append("wait " + name)
                now[0] += .5
            c.wait.side_effect = wait
            q.children[c] = name
            return c
        ask, fetch = child("ask"), child("fetch")
        q.wsl.add(ask)
        Path(self.job["hold"]).touch()
        with patch.object(time, "monotonic", side_effect=lambda: now[0]), patch.object(time, "sleep") as sleep, \
                patch.object(pc, "manifest", side_effect=AssertionError):
            q.run()
        self.assertEqual(events[:2], ["close ask", "close fetch"])
        self.assertLess(fetch.wait.call_args.kwargs["timeout"], ask.wait.call_args.kwargs["timeout"])
        sleep.assert_called_once_with(pc.WATCH - 1)
        self.assertFalse(q.children)
        maths.known_files.assert_not_called()

    def test_hold_during_watcher_wait_keeps_the_deadline(self):
        q = self.queue()
        probe, fetch = Mock(), Mock()
        q.children = {probe: "probe", fetch: "download"}
        q.wsl.add(probe)
        with patch.object(time, "monotonic", return_value=2), patch.object(time, "sleep") as sleep:
            Path(self.job["hold"]).touch()
            with self.assertRaises(pc.Stop):
                q.end(probe)
            q.end(fetch)
            sleep.assert_called_once_with(pc.WATCH)

    def test_busy_before_read_or_manifest_repair(self):
        with maths.count_lock(self.work / "queue"):
            self.assertIn("already running", pc.export(self.work)["stopped"])
        folder = self.work / "records" / "2026-01-01"
        folder.mkdir(parents=True)
        (folder / "test.jsonl").touch()
        with patch.object(pc, "manifest", side_effect=AssertionError), \
                patch.object(pc.linux, "export", side_effect=AssertionError), \
                patch.object(pc, "occupied", side_effect=["busy_file", "", "active folder"]):
            self.assertEqual(pc.export(self.work)["stopped"], "busy_file")
            self.assertEqual(pc.export(self.work)["stopped"], "active folder")

    def test_stalled_file_does_not_take_the_rest_of_the_window(self):
        self.stall()
        self.use(patch.object(pc, "STALL", .15))
        self.use(patch.object(maths, "known_files", return_value={SHA, "d" * 64}))
        self.job["files"].append(dict(self.f, sha256="d" * 64))
        q = self.queue()
        self.assertIn("2 waiting (no reply)", q.run())
        self.assertFalse(q.children)
        self.assertEqual([x["causes"] for x in q.history.failures.values()], [{"no reply": 1}] * 2)

    def test_preparation_does_not_start_the_card_timer(self):
        def slow(action, plan, *args):
            if action != "ask":
                return fake(action, plan, *args)
            replies = self.work / json.loads(plan.read_bytes())["replies"]
            # The file that starts the timer comes last, and the program stays until its card was seen: no step of it has to be quick.
            return [sys.executable, "-c", "import pathlib, sys, time; time.sleep(.2); print(sys.argv[2], flush=True); "
                    "r = pathlib.Path(sys.argv[1]); (r / 'ready').touch(); (r / 'loading').touch(); "
                    "next((1 for _ in range(6000) if (r / 'confirmed').exists() or time.sleep(.01)), 0)", str(replies), CUDA]
        self.use(patch.object(pc, "command", side_effect=slow))
        self.use(patch.object(pc, "VERIFY", .08))
        self.assertIn("1 waiting (record refused)", self.queue().run())

    def test_the_words_of_a_program_do_not_count_before_it_is_ready(self):
        def early(action, plan, *args):
            if action != "ask":
                return fake(action, plan, *args)
            replies = self.work / json.loads(plan.read_bytes())["replies"]
            return [sys.executable, "-c", "import pathlib, sys, time; print(sys.argv[2], flush=True); r = pathlib.Path(sys.argv[1]); (r / 'loading').touch(); "
                    "next((1 for _ in range(6000) if (r / 'confirmed').exists() or time.sleep(.01)), 0)", str(replies), CUDA]
        self.use(patch.object(pc, "command", side_effect=early))
        self.use(patch.object(pc, "VERIFY", .2))
        self.assertIn("1 waiting (GPU use not confirmed)", self.queue().run())

    def test_time_runs_out(self):
        self.stall()
        self.job["until"] = time.time() + .5
        queue = self.queue()
        queue.run()
        self.assertEqual(queue.stopped, "outside the window")
        self.assertFalse(queue.children)
        self.assertFalse((self.work / "failures.json").exists())

    def test_short_hours_leave_a_long_download(self):
        big = dict(self.f, sha256="d" * 64, bytes=6_000_000_000)
        self.job["settings"] = dict(SETTINGS, download_mb_s=4)
        for hours, done in ((.5, [self.f]), (.8, [self.f]), (1, [big, self.f])):
            self.job.update(files=[big, self.f], until=time.time() + hours * 3600)
            q = self.queue()
            q.known.add(big["sha256"])
            q.preflight = lambda todo: todo
            q.process = Mock()
            notes = q.run()
            self.assertEqual([call.args[0]["sha256"] for call in q.process.call_args_list], [f["sha256"] for f in done])
            self.assertEqual("1 waiting (download longer than half of the hours left)" in notes, len(done) == 1)

    def test_download_keeps_to_its_pace(self):
        history = self.queue().history
        for pace, slept in ((None, 0), (4, 1)):
            folder = history.begin(self.f)
            with patch.object(copies, "time", wraps=time) as clock:
                clock.monotonic.return_value = 5
                clock.sleep.side_effect = None
                clock.sleep.return_value = None
                copies.fetch(self.f, folder, folder.with_suffix(".json"), 0, 100, pace)
            waits = [round(c.args[0], 3) for c in clock.sleep.call_args_list]
            self.assertEqual(len(waits), slept)
            self.assertEqual(waits, [round(self.f["bytes"] / pace - .25, 3)] if pace else [])
            history.remove(history.key(self.f))
        self.job["settings"] = dict(SETTINGS, download_mb_s=4)
        q = self.queue()
        with patch.object(q, "start") as start:
            pc.Queue.download(q, self.f)
        self.assertEqual(json.loads(start.call_args.args[1].read_bytes())["pace"], 4e6)

    def test_no_card_and_prefetch(self):
        self.stall()
        self.use(patch.object(maths, "known_files", return_value={SHA, "d" * 64}))
        self.use(patch.object(pc, "VERIFY", .2))
        self.job["files"].append(dict(self.f, sha256="d" * 64))
        q = self.queue()
        overlap = []
        start = q.start
        def see(action, *args):
            if action == "fetch":
                overlap.append(len(q.children))
            return start(action, *args)
        q.start = see
        self.assertIn("2 waiting (GPU use not confirmed)", q.run())
        self.assertEqual(overlap, [0, 1])
        self.assertFalse(pc.linux.export(q.results)["records"])

    def test_stranded_download_and_shortages_leave_room_for_the_next_file(self):
        self.job["settings"] = dict(SETTINGS, download_mb_s=0)
        history = self.queue().history
        folder = history.begin(self.f)
        part = folder / "test.gguf.part"
        part.write_bytes(b"not in the journal")
        big = dict(self.f, sha256="d" * 64, bytes=2 * pc.GIB)
        hungry = dict(self.f, sha256="e" * 64)
        self.job["files"] = [big, hungry, self.f]
        q = self.queue()
        q.known.update([big["sha256"], hungry["sha256"]])
        q.room = lambda need: need < pc.GIB
        q.memory = lambda f: 1 if f == hungry else 8 * pc.GIB
        notes = q.run()
        self.assertEqual((q.completed, q.stopped), (1, ""))
        self.assertIn("1 waiting (low disk)", notes)
        self.assertIn("1 waiting (low memory or disk)", notes)
        for f in (big, hungry):
            self.assertFalse(q.history.attempts(f, q.version(f)))
        self.assertFalse(self.queue().history.fetched)
        self.assertIn(folder.name, (self.work / "cleanup.json").read_text())
        self.assertEqual(part.read_bytes(), b"not in the journal")

    def test_resources_come_back(self):
        q = self.queue()
        q.room = self.use(patch.object(q, "room", side_effect=[False, True, True, True, True]))
        mem = self.use(patch.object(q, "memory", side_effect=[1, 8 * pc.GIB]))
        count = self.use(patch.object(q, "count", return_value=0))
        q.run()
        self.assertEqual(mem.call_count, 2)
        count.assert_called_once()
        self.assertFalse((self.work / "failures.json").exists())

    def test_engine_shortage_retries_without_a_strike(self):
        (self.work / "low").touch()
        q = self.queue()
        q.run()
        self.assertEqual(q.completed, 1)
        self.assertFalse(q.history.failures)

    def test_server_allocation_failure_stays_in_the_log(self):
        def fail(action, *args):
            if action == "ask":
                return [sys.executable, "-c", "print('private: cudaMalloc failed'); raise SystemExit(1)"]
            return fake(action, *args)
        self.use(patch.object(pc, "command", side_effect=fail))
        q = self.queue()
        self.assertEqual(q.run(), ["1 waiting (low memory or disk)"])
        self.assertFalse(q.history.attempts(self.f, q.version(self.f)))
        self.assertTrue(any("private" in p.read_text() for p in self.work.glob("replies-*.log")))

    def test_broken_download_gets_a_second_try_without_a_strike(self):
        def fail(action, *args):
            if action == "fetch":
                return [sys.executable, "-c", "raise ValueError('short download')"]
            return fake(action, *args)
        self.use(patch.object(pc, "command", side_effect=fail))
        q = pc.Queue(self.work, self.job)
        self.assertIn("1 waiting (download failed)", q.run())
        self.assertEqual([call.args[0] for call in pc.command.call_args_list], ["version", "fetch", "fetch"])
        self.assertFalse(q.history.attempts(self.f, q.version(self.f)))

    def test_failures_follow_program(self):
        def fail(action, *args):
            if action == "ask":
                return [sys.executable, "-c", f"raise ValueError({time.time()})"]
            return fake(action, *args)
        self.use(patch.object(pc, "command", side_effect=fail))
        for _ in range(3):
            self.queue().run()
        q = self.queue()
        self.assertFalse(q.ready(self.f))
        with patch.object(q, "version", return_value="new"):
            self.assertTrue(q.ready(self.f))
        q.known.add("f" * 64)
        self.assertTrue(q.ready(dict(self.f, sha256="f" * 64)))

    def test_wrong_version_and_missing_output_are_never_sent(self):
        status = copies.VERSION
        def finish(action, plan, distro, private):
            if action != "ask":
                return fake(action, plan, distro, private)
            maths.write(plan.with_suffix(".version"), "missing")
            out = self.work / json.loads(plan.read_bytes())["replies"]
            (out / "loading").touch()
            return [sys.executable, "-c", f"import sys, time; print({CUDA!r}, flush=True); open(sys.argv[1], 'w').close(); "
                    f"time.sleep(.12); raise SystemExit({status})", str(out / "ready")]
        self.use(patch.object(pc, "command", side_effect=finish))
        self.assertIn("found missing", str(self.queue().run()))
        self.assertFalse((self.work / "failures.json").exists())
        status = 0
        self.assertIn("1 waiting (record refused)", self.queue().run())
        self.assertFalse(pc.export(self.work)["records"])

    def test_ownership(self):
        history = self.queue().history
        folder = history.begin(self.f)
        path = folder / self.f["file"]
        early, late = (folder / (path.name + n + ".xnnpack_cache") for n in ("_early", "_late"))
        early.touch()
        copies.fetch(self.f, folder, folder.with_suffix(".json"), 0, 100)
        link = folder / "test.gguf_link.xnnpack_cache"
        other = folder / "other"
        other.write_bytes(b"private")
        link.symlink_to(other)
        late.touch()
        foreign = folder / "test.gguf_foreign.xnnpack_cache"
        foreign.touch()
        history.remove(history.key(self.f))
        self.assertEqual(set(folder.iterdir()), {early, late, link, other, foreign})
        self.assertEqual(link.read_bytes(), b"private")

    def test_link_in_place_of_folder_and_a_partial_download(self):
        history = self.queue().history
        folder = history.begin(self.f)
        with patch.object(copies.answers.model_bits, "open_hub", side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                copies.fetch(self.f, folder, folder.with_suffix(".json"), 0, 100)
        part = folder / "test.gguf.part"
        self.assertTrue(part.exists())
        elsewhere = folder.rename(self.work / "moved")
        folder.symlink_to(elsewhere, target_is_directory=True)
        history.remove(history.key(self.f))
        self.assertTrue(part.exists())
        folder.unlink()
        elsewhere.rename(folder)
        self.job["files"] = []
        self.queue().run()
        self.assertFalse(folder.exists())

    def test_connection_lost_or_clock_stops_sending(self):
        for stream in (io.StringIO(""), io.StringIO("0\n")):
            q = self.queue()
            q.listen(stream)
            q.run()
            self.assertIn("lost connection", q.stopped)
            self.assertFalse(q.children)
        for age, stops in ((9, False), (-3, False), (16, True), (-6, True)):  # the clocks differ, a word comes late, none comes
            with self.subTest(age=age):
                q = self.queue()
                q.lease = time.time() - age
                if stops:
                    with self.assertRaises(pc.Stop):
                        q.check()
                    self.assertEqual(q.stopped, "no word from the clock computer")
                else:
                    q.check()

    def test_read_only_collection_after_stop_and_before_next_probe(self):
        other = dict(self.f, sha256="d" * 64)
        self.job["files"].append(other)
        q = self.queue()
        q.known.add(other["sha256"])
        process = q.process
        def stop_second(f, following):
            if f == other:
                raise pc.Stop("outside the window")
            process(f, following)
        q.process = stop_second
        q.run()
        self.assertEqual((q.completed, q.stopped), (1, "outside the window"))
        report = pc.export(self.work, dict(no_repair=True))
        self.assertEqual(len(report["records"]), 1)

        # A crash just after the install can leave the old manifest in place.
        maths.write(q.results / pc.linux.MANIFEST, dict(campaign="records", files={}, notes=[]))
        self.assertTrue(pc.export(self.work, dict(no_repair=True))["behind"])
        q = self.queue()
        q.probe = Mock(side_effect=pc.Stop("outside the window"))
        q.run()
        q.probe.assert_called_once()
        self.assertEqual(pc.export(self.work, dict(no_repair=True))["records"], report["records"])

    def test_after_a_restart_the_manifest_can_lag_a_record(self):
        r = result(self.f)
        name = r["date"] + "/" + maths.stem(r) + "__gpu.jsonl"
        maths.write(self.work / "records" / name, r)
        with patch.object(pc, "manifest", side_effect=AssertionError):
            self.assertTrue(pc.export(self.work, dict(no_repair=True))["behind"])
        for _ in range(2):
            self.assertEqual(pc.export(self.work)["records"], {name: maths.line(r)})

    def test_no_start_before_the_window_or_without_a_tool(self):
        q = self.queue()
        self.assertFalse(q.ready(dict(self.f, runtime="executorch")))
        self.job["start"] += 30
        q.run()
        pc.command.assert_not_called()

    def test_child_probes_the_installed_version(self):
        import windows_answer_child as child
        plan = self.work / "check.job"
        maths.write(plan, dict(file=self.f))
        with patch.object(child, "guard"), patch.object(copies.answers, "installed", return_value="server"), \
                patch.object(maths, "engine", return_value=SETTINGS["versions"]["llama.cpp"]):
            self.assertEqual(child.main("version", plan), 0)
            self.assertEqual(json.loads(plan.with_suffix(".version").read_bytes()), SETTINGS["versions"]["llama.cpp"])
        with patch.object(child, "guard"), patch.object(copies.answers, "installed", return_value=None):
            self.assertEqual(child.main("version", plan), 0)
            self.assertEqual(json.loads(plan.with_suffix(".version").read_bytes()), "missing")

    def test_processor_guard_and_unsuccessful_version(self):
        import windows_answer_child as child
        plan = self.work / "check.job"
        maths.write(plan, dict(file=self.f))
        with patch.object(child, "guard", side_effect=OSError("cannot start")), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(child.main("version", plan), copies.GUARD)
        with patch.object(child, "guard"), patch.object(maths, "computer", return_value=("Windows", "unknown")):
            self.assertEqual(child.main("version", plan), copies.MACHINE)
        version = SETTINGS["versions"]["llama.cpp"].removeprefix("llama.cpp ")
        failed = subprocess.CompletedProcess([], 1, stdout="", stderr=version)
        with patch.object(child, "guard"), patch.object(copies.answers, "installed", return_value="server"), \
                patch.object(subprocess, "run", return_value=failed), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(child.main("version", plan), copies.LOAD)

    def test_guard_failure_in_a_fresh_interpreter_uses_the_windows_shim(self):
        run = """import subprocess, sys, types
from importlib.machinery import PathFinder
import windows_answer_child as child
child.os = types.SimpleNamespace(name="nt")
sys.modules.pop("fcntl", None)
sys.meta_path.insert(0, PathFinder)  # Look on the path before Linux's built-in fcntl.
sys.modules["msvcrt"] = types.ModuleType("msvcrt")
def fail():
    raise OSError("guard failed")
child.windows_job = fail
code = child.main("version", None)
import fcntl
assert child.Path(fcntl.__file__).parent == child.Path(child.__file__).parent / "lib/windows"
sys.exit(code)
"""
        result = subprocess.run([sys.executable, "-B", "-c", run], cwd=pc.CHILD.parent, capture_output=True)
        self.assertEqual(result.returncode, copies.GUARD, result.stderr)
        self.assertIn(b"guard failed", result.stderr)

    def test_probes_before_download_and_question_pin(self):
        other = dict(self.f, runtime="litert-lm", sha256="a" * 64)
        self.job["files"].append(other)
        q = self.queue()
        q.known.add(other["sha256"])
        q.probe = Mock(side_effect=["missing", "litert-lm 0.19.0"])
        notes = " ".join(q.run())
        self.assertIn(q.version(self.f), notes)
        self.assertIn("found missing", notes)
        self.assertIn(q.version(other), notes)
        self.assertIn("found litert-lm 0.19.0", notes)
        pc.command.assert_not_called()
        data = self.work / "questions"
        data.write_bytes(b"changed")
        with patch.object(maths, "DATA", data):
            self.assertIn("2 waiting (missing or changed questions)", self.queue().run())
        pc.command.assert_not_called()

    def test_wsl_timeout_leaves_native_work_and_a_hold_ends_the_probe(self):
        mlx = dict(self.f, runtime="mlx-swift", owner="wsl", sha256="d" * 64)
        self.job["files"].insert(0, mlx)
        self.job["wsl_distro"] = "Distro"
        self.use(patch.object(maths, "known_files", return_value={SHA, mlx["sha256"]}))
        request_hold = False
        def cold(action, plan, distro, private):
            if not distro:
                return fake(action, plan, distro, private)
            return [sys.executable, "-c", "import sys; " + ("open('hold','w').close(); " if request_hold else "")
                    + "sys.stdin.read()"]
        self.use(patch.object(pc, "command", side_effect=cold))
        self.assertGreaterEqual(pc.PROBE, 30)
        self.use(patch.object(pc, "WATCH", .05))
        for seconds in (.3, 3, 30):         # on a busy computer the native program answers late too
            q = self.queue()
            with patch.object(pc, "PROBE", seconds), patch.object(q, "process") as process:
                self.assertIn("WSL did not answer", str(q.run()))
            if process.called: break
        process.assert_called_once_with(self.f, None)
        request_hold = True         # it ends the question long before its time is over
        q = self.queue()
        with patch.object(q, "process", side_effect=AssertionError):
            q.run()
        self.assertEqual(q.stopped, "hold")
        self.assertFalse(q.children)

    def pair(self):
        mate = dict(self.f, runtime="mlx-swift", owner="wsl", sha256="d" * 64, mark="sha256:" + "d" * 64)
        self.f.update(pair=mate["mark"], alternatives={"sha256:" + "e" * 64: "wsl"})
        self.job["files"].append(mate)
        maths.known_files.return_value.add(mate["sha256"])
        return mate

    def test_pair_waits_for_wsl_and_its_program_before_any_download(self):
        self.pair()
        for distro, version, reason in (("", None, "no WSL distribution"), ("Distro", None, "WSL did not answer"),
                                        ("Distro", "missing", "found missing")):
            self.job["wsl_distro"] = distro
            q = self.queue()
            q.probe = lambda action, f: version if q.distro(f) else q.version(f)
            notes = q.run()
            self.assertIn(reason, str(notes))
            self.assertIn("1 waiting (no comparable MLX file of this model and size)", notes)
        pc.command.assert_not_called()
        pc.card.assert_not_called()

    def test_linux_alternative_and_empty_pair_can_run_without_wsl(self):
        self.pair()
        for pair, others in ((self.f["pair"], {"sha256:" + "e" * 64: "linux-cpu"}), ("", {})):
            self.f.update(pair=pair, alternatives=others)
            q = self.queue()
            with patch.object(q, "process") as process:
                self.assertEqual(q.run(), ["1 waiting (no WSL distribution)"])
                process.assert_called_once_with(dict(self.f, pair=next(iter(others), "")), None)
                self.assertEqual(self.f["pair"], pair)

    def test_a_local_count_satisfies_the_pair_without_wsl(self):
        mate = self.pair()
        record = dict(result(mate), sha256=mate["sha256"], on="Linux x86_64")
        maths.write(self.work / "records" / record["date"] / (maths.stem(record) + "__gpu.jsonl"), record)
        q = self.queue()
        with patch.object(q, "process") as process:
            self.assertEqual(q.run(), [])
            process.assert_called_once_with(self.f, None)
            self.assertEqual(q.already, 1)

    def test_lost_program_after_preflight_stops_the_dependent_file(self):
        mate = self.pair()
        self.job["wsl_distro"] = "Distro"
        self.job["files"].reverse()
        q = self.queue()
        q.probe = lambda action, f: q.version(f)
        def lose(f, following):
            q.unavailable[f["runtime"]] = "WSL did not answer"
        with patch.object(q, "process", side_effect=lose) as process:
            self.assertIn("1 waiting (no comparable MLX file of this model and size)", q.run())
            process.assert_called_once_with(mate, self.f)

    def test_wsl_and_busy(self):
        f = dict(self.f, runtime="mlx-swift", owner="wsl")
        self.assertFalse(self.queue().ready(f))
        self.job["wsl_distro"] = "Distro"
        self.assertTrue(self.queue().ready(f))
        with patch.object(pc.windows_pc, "memory", return_value=(10000, 8000)):
            self.assertEqual(self.queue().memory(f), 4096)
        marker = self.work / "busy"
        marker.touch()
        self.assertTrue(pc.occupied(pc.markers(dict(busy_file=str(marker)))))
        self.assertTrue(pc.occupied(pc.markers(dict(active_dir=str(self.work)))))

    def test_wsl_probe_files_watcher_and_ask_start_limit(self):
        mlx = dict(self.f, runtime="mlx-swift", owner="wsl", sha256="d" * 64)
        self.job["wsl_distro"] = "Distro"
        self.job["files"].insert(0, mlx)
        q = self.queue()
        q.known.add(mlx["sha256"])
        q.memory = lambda f: 8 * pc.GIB
        def cold(action, plan, distro, private):
            if action == "ask" and distro:
                return [sys.executable, "-c", "import sys; sys.stdin.read()"]
            return fake(action, plan, distro, private)
        self.use(patch.object(pc, "command", side_effect=cold))
        self.use(patch.object(pc, "PROBE", .3))
        self.use(patch.object(pc, "WATCH", .06))
        # Only the Linux that stays silent meets the short limit. On a busy machine a probe's Python starts slowly.
        probe = q.probe
        def patient(action, f):
            with patch.object(pc, "PROBE", 30):
                return probe(action, f)
        q.probe = patient
        start = time.monotonic()
        for _ in range(2):
            self.assertEqual(q.probe("version", mlx), q.version(mlx))
        self.assertGreaterEqual(time.monotonic() - start, 2 * pc.WATCH)
        self.assertEqual(len(list(self.work.glob("probe-*.version"))), 2)
        self.assertIn("1 waiting (WSL did not answer)", q.run())
        self.assertEqual(q.completed, 1)
        self.assertFalse(q.history.attempts(mlx, q.version(mlx)))


class Clock(Fixture):
    def report(self, change=False):
        r = result(self.f)
        if change:
            r["right"] = "0" * 300
        name = r["date"] + "/" + maths.stem(r) + "__gpu.jsonl"
        line = maths.line(r)
        return dict(campaign="records", files={name: hashlib.sha256(line.encode()).hexdigest()},
                    records={name: line}, notes=[])

    def test_lost_read_and_replay(self):
        self.use(patch.object(maths, "RESULTS", self.work / "results"))
        self.use(patch.object(home.dj, "LOG_DIR", self.work))
        self.use(patch.object(home.week, "host_facts", return_value=dict(ssh="example", root="root")))
        self.use(patch.dict(os.environ))
        report = self.report()
        self.use(patch.object(home, "read", side_effect=[ConnectionError, report, report]))
        self.use(patch.object(home, "committed", return_value=False))
        self.use(patch.object(home.answers_list, "verdicts", return_value=[{"mark": "sha256:" + SHA, "ok": False}]))
        post = self.use(patch.object(subprocess, "run"))
        args = SimpleNamespace(collect=True, no_post=False)
        schedule = dict(devices={"winpc": {"answers": dict(SETTINGS, post=True)}})
        text = self.use(contextlib.redirect_stdout(io.StringIO()))
        self.assertEqual(home.run(schedule, args), 1)
        self.assertIn("collection incomplete", text.getvalue())
        home.run(schedule, args)
        home.run(schedule, args)
        self.assertIn("failed 300/300", text.getvalue())
        post.assert_called_once()
        self.assertIn("--answers", post.call_args.args[0])

    def test_post_retry_and_commit_before_receipt(self):
        self.use(patch.object(maths, "RESULTS", self.work / "results"))
        report = self.report()
        receipt = self.work / "receipt"
        post = self.use(patch.object(subprocess, "run", side_effect=[subprocess.CalledProcessError(1, "post"), None]))
        committed = self.use(patch.object(home, "committed", return_value=False))
        def collect(path):
            counts = home.Collection(path)
            counts.take(report)
            counts.post(True)
        with self.assertRaises(subprocess.CalledProcessError):
            collect(receipt)
        self.assertFalse(receipt.exists())
        collect(receipt)
        self.assertTrue(receipt.exists())
        committed.return_value = True
        collect(self.work / "lost")
        self.assertEqual(post.call_count, 2)

    @contextlib.contextmanager
    def link(self):
        with patch.object(home, "time", wraps=time) as clock, patch.object(subprocess, "Popen") as start:
            def advance(seconds):
                clock.monotonic.return_value += seconds
            clock.monotonic.return_value = 0
            clock.sleep.side_effect = advance
            link = start.return_value.__enter__.return_value
            link.poll.side_effect = lambda: None if clock.monotonic() < 64 else 0
            link.communicate.return_value = (b'{"completed":0,"stopped":"","notes":[]}', None)
            link.returncode = 0
            yield link, clock

    def test_count_books_and_yields_to_another_booking(self):
        self.use(patch.object(home.dj, "LOG_DIR", self.work))
        self.use(patch.object(home.ex, "root", return_value="root"))
        facts = dict(book=["write"], booked=["bookings"], in_use=["users"])
        commands = []
        def check(command, timeout):
            commands.append(command)
            if command[0] == "bookings":
                owner = commands[0][-1]
                return 1, owner if clock.monotonic() < 60 else owner + "\nother"
            return 0, ""
        self.use(patch.object(home.dj, "sh", side_effect=check))
        with self.link() as (link, clock):
            pipe = link.stdin
            home.launch(facts, self.job)
            self.assertEqual(pipe.flush.call_count, 30)
            pipe.close.assert_called_once()
        hours = [time.strftime("%Y-%m-%dT%H:%M", time.localtime(self.job[k])) for k in ("start", "until")]
        self.assertEqual(commands[0][:-1], ["write", "booked", *hours])
        self.assertEqual([cmd[0] for cmd in commands[1:-1]], ["bookings", "users"] * 2 + ["bookings"])
        self.assertEqual(commands[-1], ["write", "free", *hours])
        commands.clear()
        with patch.object(subprocess, "Popen", side_effect=OSError), self.assertRaises(OSError):
            home.launch(facts, self.job)
        self.assertEqual(commands[-1], ["write", "free", *hours])

    def test_usage_checks_before_and_between_files(self):
        schedule = json.loads(home.SCHEDULE.read_bytes())
        self.use(patch.object(home.dj, "next_firing", return_value=None))
        self.use(patch.object(home.dj, "LOG_DIR", self.work))
        self.use(patch.object(home.ex, "root", return_value="root"))
        facts = dict(hold=self.job["hold"])
        self.assertIsNone(home.window(schedule, SETTINGS, facts, [self.f]))
        self.assertTrue(pc.occupied(pc.markers(dict(active_dir=str(self.work / "missing")))))
        with patch.object(Path, "lstat", side_effect=PermissionError):
            self.assertTrue(home.held(facts))
            self.assertTrue(pc.occupied(pc.markers(dict(busy_file="busy"))))
        with patch.object(Path, "iterdir", side_effect=PermissionError):
            self.assertTrue(pc.occupied(pc.markers(dict(active_dir="active"))))
        facts.update(in_use=["users"], booked=["bookings"])
        check = self.use(patch.object(home.dj, "sh", return_value=(124, "timeout")))
        self.assertIsNone(home.window(schedule, SETTINGS, facts, [self.f]))
        check.return_value = (0, "")
        job = home.window(schedule, SETTINGS, facts, [self.f])
        check.reset_mock()
        check.side_effect = [(0, ""), (0, ""), (0, ""), (127, "missing")]
        with self.link() as (pc_link, clock):
            pipe = pc_link.stdin
            home.launch(facts, job)
            self.assertEqual(clock.monotonic(), 30)
            self.assertEqual(pipe.write.call_count, 16)  # Job and fifteen two-second renewals.
            pipe.close.assert_called_once()
        self.assertEqual([call.args[0][0] for call in check.call_args_list], ["bookings", "users"] * 2)

        other = dict(self.f, sha256="d" * 64)
        self.job["files"].append(other)
        q = self.queue()
        q.known.add(other["sha256"])
        q.preflight = lambda todo: todo
        q.process = Mock()
        q.lease = time.time()
        q.pause = Mock(side_effect=pc.Stop("hold or lost connection"))
        q.run()
        q.process.assert_called_once_with(self.f, other)

    def test_later_booking_leaves_the_hours_before_it(self):
        self.use(patch.object(home.dj, "next_firing", return_value=None))
        self.use(patch.object(home.dj, "LOG_DIR", self.work))
        schedule, taken = json.loads(home.SCHEDULE.read_bytes()), []
        def look(command, timeout):
            hours = [home.datetime.datetime.fromisoformat(x) for x in command[1:]]
            return int(hours[1] - hours[0] > home.datetime.timedelta(minutes=taken[0])), ""
        self.use(patch.object(home.dj, "sh", side_effect=look))
        for free, got in ((300, 4), (130, 2), (70, 1), (50, None)):
            taken[:] = [free]
            job = home.window(schedule, dict(SETTINGS, hours=4), dict(booked=["look"]), [self.f])
            self.assertEqual(job and round((job["until"] - job["start"]) / 3600, 2), got)
        taken[:] = [20]
        self.assertIsNone(home.window(schedule, dict(SETTINGS, hours=.6), dict(booked=["look"]), [self.f]))

    def test_clock_gives_way_to_the_local_hold(self):
        schedule = json.loads(home.SCHEDULE.read_bytes())
        self.use(patch.object(home.dj, "next_firing", return_value=None))
        self.use(patch.object(home.dj, "LOG_DIR", self.work))
        facts = dict(hold=self.job["hold"], busy_file="busy", active_dir="marks", wsl_distro="Distro")
        job = home.window(schedule, SETTINGS, facts, [self.f])
        self.assertNotIn("hold", job)
        self.assertEqual(job["wsl_distro"], "Distro")
        self.assertLessEqual(job["until"] - job["start"], SETTINGS["hours"] * 3600)
        Path(facts["hold"]).touch()
        self.assertIsNone(home.window(schedule, SETTINGS, facts, [self.f]))

    def clock(self):
        self.use(patch.dict(os.environ))
        self.use(patch.object(maths, "RESULTS", self.work / "results"))
        self.use(patch.object(home.dj, "LOG_DIR", self.work))
        self.use(patch.object(home.dj, "next_firing", return_value=None))
        self.use(patch.object(home, "committed", return_value=False))
        self.view = self.work / "view.json"
        self.facts = dict(ssh="example", root="root", hold=self.job["hold"], busy_file="busy", answers={"view": str(self.view)})
        self.use(patch.object(home.week, "host_facts", return_value=self.facts))
        self.hashes = self.use(patch.object(home.ex, "host_mismatch", return_value=[]))
        self.read = self.use(patch.object(home, "read", return_value=None))
        self.launch = self.use(patch.object(home, "launch", return_value=dict(completed=0, stopped="", notes=[])))
        self.inventory = self.use(patch.object(home.to_count, "inventory", return_value=[self.f]))
        self.text = self.use(contextlib.redirect_stdout(io.StringIO()))
        self.args = SimpleNamespace(collect=False, start=True, no_auto=False, no_post=False)
        self.schedule = json.loads(home.SCHEDULE.read_bytes())

    def test_auto_stops_when_the_chosen_schedule_changes(self):
        launch = home.launch
        self.clock()
        self.launch.side_effect = launch
        self.view.touch()
        path = self.work / "chosen.json"
        def switch(auto):
            self.schedule["devices"]["winpc"]["answers"]["auto"] = auto
            path.write_text(json.dumps(self.schedule))
        for flags, renewals in (([], 30), (["--start"], 32)):
            switch(True)
            with self.link() as (link, clock), patch.object(sys, "argv", ["windows_count.py", "--schedule", str(path), *flags]):
                pipe = link.stdin
                pipe.flush.side_effect = lambda: switch(False) if clock.monotonic() == 32 else None
                self.assertEqual(home.main(), 0)
                self.assertEqual(pipe.flush.call_count, renewals)
                pipe.close.assert_called_once()

    def test_cached_page_replaced_only_after_validation(self):
        self.use(patch.object(home.dj, "LOG_DIR", self.work))
        source = self.work / "public.json"
        fetch = self.use(patch("urllib.request.urlopen", side_effect=lambda url, timeout: source.open("rb")))
        source.write_text(json.dumps(dict(rows=[], views=[dict(id="new")], numbers={})))
        path = home.page({})
        self.assertEqual(path.parent, self.work)
        self.assertEqual(path.read_bytes(), source.read_bytes())
        self.assertEqual(fetch.call_args.args[0], "https://john-rocky.github.io/edge-llm-bench/view.json")
        source.write_text(json.dumps(dict(rows=[], views=[dict(id="day")], numbers={})))
        def age(hours):
            stamp = time.time() - hours * 3600
            os.utime(path, (stamp, stamp))
        age(19)
        self.assertNotEqual(home.page({}).read_bytes(), source.read_bytes())
        fetch.assert_called_once()
        age(21)
        good = source.read_bytes()
        self.assertEqual(home.page({}).read_bytes(), good)
        age(21)
        stamp = path.stat().st_mtime
        for bad in ("{", '{"rows":[],"views":[{"id":"day"}],"numbers":[]}', None):
            if bad is None:
                source.unlink()
            else:
                source.write_text(bad)
            self.assertEqual(home.page({}).read_bytes(), good)
            self.assertEqual(path.stat().st_mtime, stamp)
        self.assertEqual(list(self.work.iterdir()), [path])
        age(9 * 24)
        with self.assertRaisesRegex(ValueError, "older than eight days"):
            home.page({})

    def test_kit_hashes_only_before_a_count(self):
        self.clock()
        self.view.touch()
        self.args.collect = True
        home.run(self.schedule, self.args)
        self.assertIn(r"root\answers-kit\scripts\windows_answers.py", home.remote("--read", self.facts))
        self.args.collect = False
        self.inventory.return_value = []
        home.run(self.schedule, self.args)
        self.hashes.assert_not_called()
        self.facts["answers"]["kit"] = r"D:\bench clone"
        self.inventory.return_value = [self.f]
        self.hashes.return_value = ["school_maths.py"]
        home.run(self.schedule, self.args)
        self.launch.assert_not_called()
        self.assertIn("school_maths.py", self.text.getvalue().splitlines()[-1])
        names = ("windows_answers.py", "windows_answer_child.py", "windows_answer_files.py", "school_maths.py")
        self.hashes.assert_called_once_with(r"D:\bench clone\scripts", {
            name: hashlib.sha256((home.ROOT / "scripts" / name).read_bytes()).hexdigest() for name in names})
        for option in ("--read", "--clock"):
            self.assertIn(r"'D:\bench clone\scripts\windows_answers.py'", home.remote(option, self.facts))
        self.hashes.return_value = []
        home.run(self.schedule, self.args)
        self.launch.assert_called_once()

    def test_recent_page_only(self):
        self.clock()
        home.run(self.schedule, self.args)
        self.assertIn("missing view.json", self.text.getvalue().splitlines()[-1])
        self.view.touch()
        old = time.time() - 9 * 86400
        os.utime(self.view, (old, old))
        home.run(self.schedule, self.args)
        self.assertIn("older than eight days", self.text.getvalue().splitlines()[-1])
        self.inventory.assert_not_called()
        self.read.assert_not_called()
        self.launch.assert_not_called()
        self.view.touch()
        home.run(self.schedule, self.args)
        self.inventory.assert_called_once_with(self.schedule["devices"], self.view)
        self.launch.assert_called_once()
        self.inventory.return_value = []
        self.assertEqual(home.run(self.schedule, self.args), 0)
        self.assertIn("no files to count", self.text.getvalue().splitlines()[-1])
        self.inventory.side_effect = ValueError("missing uncoloured")
        self.assertEqual(home.run(self.schedule, self.args), 1)
        self.assertIn("inventory failed", self.text.getvalue().splitlines()[-1])
        self.assertIn("uncoloured", self.text.getvalue().splitlines()[-1])
        self.launch.assert_called_once()

    def test_auto_runtimes_and_manual_start(self):
        self.clock()
        self.view.touch()
        files = [self.f, dict(self.f, runtime="litert-lm"), dict(self.f, runtime="mlx-swift", owner="wsl")]
        self.inventory.return_value = files
        settings = self.schedule["devices"]["winpc"]["answers"]
        settings["auto"] = True
        self.args.start = False
        home.run(self.schedule, self.args)
        self.assertEqual(self.launch.call_args.args[1]["files"], [self.f])
        self.assertEqual(settings["runtimes"], ["llama.cpp"])
        settings["runtimes"] = ["litert-lm"]
        home.run(self.schedule, self.args)
        self.assertEqual(self.launch.call_args.args[1]["files"], [files[1]])
        self.args.start = True
        home.run(self.schedule, self.args)
        self.assertEqual(self.launch.call_args.args[1]["files"], files)

    def test_private_settings_and_markers(self):
        self.clock()
        private = dict(python="Python With Spaces", env={"LLAMA_SERVER": "server"},
                       wsl_python="python-linux", wsl_env={"CUDA_HOME": "cuda", "LD_LIBRARY_PATH": "lib"})
        active = self.work / "marks"
        active.mkdir()
        self.facts.update(busy_file="busy", active_dir=str(active), wsl_distro="Distro")
        self.facts["answers"].update(private)
        job = home.window(self.schedule, SETTINGS, self.facts, [self.f])
        self.assertEqual(job["answers"], private)
        with patch.object(home.ex, "root", return_value="root"):
            remote = home.remote("--read", self.facts)
        self.assertIn("'Python With Spaces'", remote)
        self.assertIn("--busy-file 'busy'", remote)
        self.assertIn(f"--active-dir '{active}'", remote)
        self.assertIn("--no-repair", remote)
        plan = self.work / "count.job"
        self.assertEqual(COMMAND("fetch", plan, "Distro", private)[0], private["python"])
        words = COMMAND("ask", plan, "Distro", private)
        self.assertIn("python-linux", words)
        self.assertIn("CUDA_HOME=cuda", words)
        self.assertIn("LD_LIBRARY_PATH=lib", words)
        with patch.object(subprocess, "Popen") as start:
            pc.Queue(self.work, job).start("fetch", plan, self.f)
            self.assertEqual(start.call_args.kwargs["env"]["LLAMA_SERVER"], "server")

    def test_hold_skips_both_reads_and_the_weekly_lock_is_not_a_heartbeat(self):
        self.clock()
        self.view.touch()
        lock = self.use(patch.object(home.dj, "device_lock_holder", return_value=None))
        hold = Path(self.job["hold"])
        hold.touch()
        home.run(self.schedule, self.args)
        self.read.assert_not_called()
        self.launch.assert_not_called()
        hold.unlink()
        self.launch.return_value.update(stopped="hold or lost connection", completed=1)
        home.run(self.schedule, self.args)
        self.read.assert_called_once()
        self.assertIn("1 still on PC", self.text.getvalue())
        self.assertIn("collected records only", self.text.getvalue())
        for _ in range(3):
            self.assertFalse(home.held(self.facts))
        lock.assert_called_once()
        (self.work / "winpc-week.json").touch()
        self.assertTrue(home.held(self.facts))

    def test_new_recovered_and_still_waiting(self):
        self.clock()
        self.view.touch()
        report = self.report()
        self.read.side_effect = [None, report, report, report]
        self.launch.side_effect = [dict(completed=1, stopped="", notes=[]), dict(completed=0, stopped="", notes=[])]
        home.run(self.schedule, self.args)
        self.assertIn("1 counted this call, 0 recovered", self.text.getvalue())
        home.run(self.schedule, self.args)
        last = self.text.getvalue().splitlines()[-1]
        self.assertIn("0 counted this call, 0 recovered", last)
        self.assertIn("1 waiting for posting", last)
        self.assertEqual(self.text.getvalue().count("Would post"), 2)
        with maths.count_lock(self.work / "windows-counts.json"):
            self.assertEqual(home.run(self.schedule, self.args), 0)
        self.assertIn("already running", self.text.getvalue().splitlines()[-1])

    def test_collection_labels_prior_notes_and_lag(self):
        self.clock()
        self.args.collect = True
        self.read.return_value = dict(campaign="records", files={}, notes=["1 waiting (file busy)"], behind=True)
        home.run(self.schedule, self.args)
        last = self.text.getvalue().splitlines()[-1]
        self.assertIn("previous run reported 1 waiting (file busy)", last)
        self.assertIn("manifest repair deferred", last)
        self.assertIn("collected records only", last)

    def test_either_denial_binds_with_a_different_schedule(self):
        self.clock()
        self.view.touch()
        path = self.work / "chosen.json"
        counts = self.schedule["devices"]["winpc"]["answers"]
        counts.update(auto=True, post=True)
        path.write_text(json.dumps(self.schedule))
        def fire(*args):
            with patch.object(sys, "argv", ["windows_count.py", "--schedule", str(path), *args]):
                self.assertEqual(home.main(), 0)
        post = self.use(patch.object(subprocess, "run"))
        fire("--no-auto")
        self.read.assert_called_once()
        self.launch.assert_not_called()
        self.read.return_value = self.report()
        fire("--no-post")
        self.launch.assert_called_once()
        post.assert_not_called()
        counts.update(auto=False, post=False)
        path.write_text(json.dumps(self.schedule))
        self.read.reset_mock()
        fire()
        self.read.assert_not_called()

    def test_shared_clock(self):
        args = SimpleNamespace(device="auto", dry_run=False, schedule=self.work / "other.json")
        settings = dict(SETTINGS)
        schedule = dict(devices=dict(winpc=dict(platform="windows", answers=settings)))
        self.use(patch.object(home.dj, "LOG_DIR", self.work))
        self.use(patch.object(home.dj, "owed_posts", return_value=[]))
        start = self.use(patch.object(subprocess, "Popen"))
        home.week.leftover(schedule, args)
        start.assert_not_called()
        settings["post"] = True
        home.week.leftover(schedule, args)
        start.assert_called_once()
        command = start.call_args.args[0]
        self.assertEqual(command[-3:], ["--schedule", str(args.schedule), "--no-auto"])
        self.assertTrue(command[-4].endswith("windows_count.py"))
        self.use(patch.object(home.dj, "NO_POST", True))
        home.week.leftover(schedule, args)
        start.assert_called_once()
        settings["auto"] = True
        home.week.leftover(schedule, args)
        self.assertEqual(start.call_args.args[0][-3:], ["--schedule", str(args.schedule), "--no-post"])
        args.dry_run = True
        home.week.leftover(schedule, args)
        self.assertEqual(start.call_count, 2)

    def test_switches_and_changed_record(self):
        self.assertIs(SETTINGS["auto"], False)
        self.assertIs(SETTINGS["post"], False)
        self.use(patch.object(maths, "RESULTS", self.work / "results"))
        self.use(patch.object(home, "committed", return_value=False))
        post = self.use(patch.object(subprocess, "run"))
        read = self.use(patch.object(home, "read"))
        text = self.use(contextlib.redirect_stdout(io.StringIO()))
        self.assertEqual(home.run(json.loads(home.SCHEDULE.read_bytes()),
                         SimpleNamespace(collect=False, start=False, no_auto=False, no_post=False)), 0)
        read.assert_not_called()
        receipt = self.work / "receipt"
        counts = home.Collection(receipt)
        counts.take(self.report(True))
        self.assertFalse(counts.got)
        self.assertTrue(counts.notes)
        self.assertFalse(maths.RESULTS.exists())
        counts.take(self.report())
        counts.post(False)
        self.assertTrue(counts.got)
        self.assertIn("Would post", text.getvalue())
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
