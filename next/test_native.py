"""Fixed counts with the package, server and console output in place of a model."""
import contextlib
from hashlib import sha256
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import engines
import llama_bench
import places
import run
from programs import llama_server_replies as server

HERE = Path(__file__).resolve().parent
TASK = dict(family="native")
CPU = (HERE / "testdata/litert-cpu.txt").read_bytes()
GPU = (HERE / "testdata/litert-gpu.txt").read_bytes()
ANDROID = (HERE / "testdata/native-litert.txt").read_bytes()


def mode(name, platform, build=None):
    entry = json.loads((HERE / f"lists/runtimes/{name}.json").read_text())
    return engines.for_task(engines.on(entry, platform, build), TASK)


def done(out, err=b""):
    return places.Done(0, out, err, 0, [], 300, False, 120)


def measure(entry, launch, replies=2, **kw):
    return run.measure(entry, "cpu", launch, 256, [], False, answer=False, prompt_tokens=1024, replies=replies, **kw)


class Native(unittest.TestCase):
    def test_package(self):
        entry = mode("litert-lm", "linux-x64")
        command, _ = engines.command(entry, ".", dict(program=sys.executable, file="model", prompt_tokens=1024,
            tokens=256, replies=2, cache="weights"), dict(threads=6, context=2048), "cpu")
        package, output = MagicMock(), io.BytesIO()
        engine = package.Benchmark.return_value.__enter__.return_value
        engine.run.return_value = SimpleNamespace(last_prefill_token_count=1024, last_decode_token_count=256,
            last_prefill_tokens_per_second=1000., last_decode_tokens_per_second=25.,
            init_time_in_second=2., init_to_first_token_time_in_second=3.064)
        with patch.dict(sys.modules, litert_lm=package), patch.object(sys, "argv", command[1:]), \
                patch.object(sys, "stdout", SimpleNamespace(buffer=output)):
            from programs import litert_lm_replies
            with patch.object(litert_lm_replies, "litert_lm", package), \
                    patch("time.perf_counter", side_effect=[2, 2, 13.264, 14, 25.264]):
                litert_lm_replies.main()
        self.assertEqual(package.Benchmark.call_count, 1)
        self.assertEqual(engine.run.call_count, 2)
        options = package.Benchmark.call_args.kwargs
        self.assertEqual([options[k] for k in ("prefill_tokens", "decode_tokens", "max_num_tokens", "cache_dir")],
                         [1024, 256, 2048, "weights"])
        result = measure(entry, done(output.getvalue(), CPU))
        self.assertIsNone(result["broken"])
        first, later = result["passes"]
        self.assertAlmostEqual(first["values"]["ttft_ms"]["v"], 1064)
        self.assertAlmostEqual(first["values"]["prefill_tps"]["v"], 1024 / 1.064)
        self.assertEqual(later["values"]["ttft_ms"]["how"], "estimate")
        self.assertIsNone(result["reply"])

    def test_server(self):
        entry = mode("llama.cpp", "linux-x64")
        command, _ = engines.command(entry, ".", dict(program="server", file="model", prompt_tokens=1024,
            tokens=256, replies=2), dict(threads=8, context=2048), "cpu")
        self.assertIn("--no-warmup", command)
        self.assertNotIn("--prompt-file", command)
        response = dict(prompt_n=1024, predicted_n=256, prompt_per_second=1024, predicted_per_second=32,
                        prompt_ms=1000, cache_n=0)
        def answer():
            return SimpleNamespace(status=200, read=lambda: json.dumps(dict(timings=response)).encode())
        out = io.BytesIO()
        with patch.object(sys, "argv", command[1:]), patch.object(sys, "platform", "linux"), \
                patch.object(sys, "stdout", SimpleNamespace(buffer=out)), patch.object(sys, "stderr", Mock()), \
                patch.object(server.socket, "socket") as sock, patch.object(server, "ready"), \
                patch.object(server.subprocess, "Popen") as start, patch.object(server.http.client, "HTTPConnection") as link:
            sock.return_value.__enter__.return_value.getsockname.return_value = ("", 1)
            link.return_value.getresponse.side_effect = answer
            child = start.return_value
            child.poll.return_value = None
            server.main()
            method, endpoint, body, _ = link.return_value.request.call_args.args
            self.assertEqual((method, endpoint), ("POST", "/completion"))
            self.assertEqual(json.loads(body), dict(prompt=[1]*1024, temperature=0, ignore_eos=True, n_predict=256,
                                                     cache_prompt=False, stream=False))
            log = out.getvalue()
            child.terminate.assert_called_once()
            for code in (0, 3):
                child.poll.return_value = code
                with self.assertRaisesRegex(SystemExit, f"exited .*code {code}") as error:
                    server.main()
                child.terminate.assert_called_once()
                failed = measure(entry, done(log, str(error.exception).encode())._replace(exit=1))
                self.assertIn(f"code {code}", failed["broken"])
                self.assertFalse(any(p["counts"] for p in failed["passes"]))
            response["cache_n"] = 1
            with self.assertRaisesRegex(SystemExit, "cache"): server.main()
        cpu = b"load_tensors: CPU model buffer size = 850 MiB"
        result = measure(entry, done(log, cpu))
        self.assertIsNone(result["broken"])
        self.assertEqual(result["passes"][1]["values"]["decode_tps"], dict(v=32, how="timed"))
        self.assertTrue(measure(entry, done(log.replace(b"1024", b"1023"), cpu))["broken"])

    def test_mlx_tokens(self):
        entry = mode("mlx", "mac-arm64")
        model, package, core = object(), Mock(), Mock()
        package.load.return_value = model, None
        core.array.side_effect = lambda ids: ids
        steps = Mock(side_effect=lambda prompt, model, max_tokens: iter(range(max_tokens)))
        output = io.BytesIO()
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "config.json").write_text('{"text_config":{"vocab_size":32000}}')
            command, _ = engines.command(entry, ".", dict(program=sys.executable, file=folder, prompt_tokens=1024,
                                         tokens=256, replies=2), {}, "gpu")
            modules = {"mlx": SimpleNamespace(core=core), "mlx.core": core, "mlx_lm": package,
                       "mlx_lm.generate": SimpleNamespace(generate_step=steps)}
            with patch.dict(sys.modules, modules), patch.object(sys, "argv", command[1:]), \
                    patch.object(sys, "stdout", SimpleNamespace(buffer=output)), \
                    patch("time.perf_counter", side_effect=[1, 2, 5, 6, 7, 8, 11, 12]):
                from programs import mlx_replies
                mlx_replies.main()
        package.load.assert_called_once_with(folder)
        self.assertEqual(steps.call_count, 2)
        self.assertEqual(core.synchronize.call_count, 2)
        for call in steps.call_args_list:
            ids, loaded = call.args
            self.assertIs(loaded, model)
            self.assertEqual(len(ids), 1024)
            self.assertEqual(ids[:4], [19700, 25679, 30444, 14747])
        result = run.measure(entry, "gpu", done(output.getvalue()), 256, [], False,
                             answer=False, prompt_tokens=1024, replies=2)
        self.assertIsNone(result["broken"])
        self.assertEqual(len(result["passes"]), 2)
        for p in result["passes"]:
            self.assertTrue(p["counts"])
            self.assertEqual(p["values"]["decode_tps"]["v"], 85)   # 255 steps after the first token
            self.assertEqual(p["values"]["prefill_tps"]["v"], 1024)
            self.assertEqual(p["values"]["ttft_ms"]["v"], 1000)
            self.assertEqual(p["outside"]["end_ms"], 5000)

    def test_prompt_split(self):
        entry = mode("mlx-swift", "mac-arm64")
        facts = dict(prompt_tokens=1024, reply_tokens=256, prefill_tps=11700., decode_tps=388., ttft_ms=87.5, outside=dict(end_ms=750.))
        def split(value):
            log = "".join(f"<<< reply {n} >>>\n{json.dumps(dict(facts, prompt_split=value))}\n" for n in (1, 2))
            return run.measure(entry, "gpu", done(log.encode(), b"device: Device(gpu, 0)\n"), 256, [], False,
                               answer=False, prompt_tokens=1024, replies=2)
        result = split("512+511+1")
        self.assertIsNone(result["broken"])
        self.assertEqual([p["prompt_split"] for p in result["passes"]], ["512+511+1"] * 2)
        for wrong in ("one step", "512+511"): self.assertIn("do not add up", split(wrong)["broken"])

    def test_a_report_too_many(self):
        entry = mode("mlx-swift", "mac-arm64")
        def measured(*speeds):
            facts = lambda v: dict(prompt_tokens=1024, reply_tokens=256, prefill_tps=11700., decode_tps=v, ttft_ms=87.5, outside=dict(end_ms=750.))
            log = "".join(f"<<< reply {n+1} >>>\n{json.dumps(facts(v))}\n" for n, v in enumerate(speeds))
            return run.measure(entry, "gpu", done(log.encode(), b"device: Device(gpu, 0)\n"), 256, [], False,
                               answer=False, prompt_tokens=1024, replies=2)
        self.assertTrue(all(p["counts"] for p in measured(388., 389.)["passes"]))
        record = measured(999., 388., 389.)
        self.assertEqual("The program printed extra reply markers.", record["broken"])
        self.assertFalse(any(p["counts"] for p in record["passes"]))

    def test_mac_prompt(self):
        with patch.object(sys, "platform", "darwin"), patch.object(server.http.client, "HTTPConnection") as link:
            link.return_value.getresponse.return_value = io.BytesIO(b'{"data":[{"meta":{"n_vocab":32000}}]}')
            self.assertEqual(server.native_body(1, 4, 256)["prompt"], [19700, 25679, 30444, 14747])

    def test_phone_iterations(self):
        entry = mode("litert-lm", "android-arm64")
        command, _ = engines.command(entry, ".", dict(file="model", prompt_tokens=1024, tokens=256, replies=2),
                                     dict(ynnpack="1", context=2048), "cpu")
        self.assertIn("--enable_ynnpack=true", command)
        self.assertIn("--benchmark_prefill_tokens=1024", command)
        self.assertIn("--num_iterations=2", command)
        self.assertNotIn("--use_session=false", command)
        log = ANDROID
        for launch in (done(log, CPU), done(b"", CPU+b"\n"+log)):
            first, later = measure(entry, launch)["passes"]
            self.assertTrue(first["counts"] and later["counts"])
            self.assertEqual(later["values"]["decode_tps"]["how"], "estimate")
            self.assertAlmostEqual(later["values"]["decode_tps"]["v"], 25)
            self.assertEqual(later["role"], "later")
        for bad in (log.replace(b"Turn 1:", b"Turn 2:"), log.replace(b"256 tokens", b"255 tokens"),
                    log.split(b"I0000")[0], log.replace(b"Decode Turn 1:", b"Decode Turn 2:\n    Decode Turn 1:")):
            self.assertTrue(measure(entry, done(bad, CPU))["broken"])

    def test_two_streams(self):
        entry = mode("litert-lm", "android-arm64")
        one, two, tail = ANDROID.split(b"I0000")
        early = b"I0000 00:00:1792000000.500000   20000 litert_lm_lib.cc:429] " + one
        late, tail = b"I0000"+two, b"I0000"+tail
        for out, err in ((late, early+tail), (late+tail, early), (early+tail, late)):
            result = measure(entry, done(out, CPU+b"\n"+err))
            self.assertIsNone(result["broken"])
            for p, speed in zip(result["passes"],(20,25)):
                self.assertAlmostEqual(speed,p["values"]["decode_tps"]["v"])
        for ambiguous in (one,early.replace(b"1792000000",b"1792000016")):
            self.assertTrue(measure(entry, done(late,CPU+b"\n"+ambiguous+tail))["broken"])

    def test_split_turn(self):
        entry = mode("litert-lm", "android-arm64")
        one, rest = ANDROID.split(b"I0000", 1)
        split = one.index(b"    Decode")
        for out, err, n in ((one[:split], one[split:], 1), (one[split:], one[:split], 1),
                            (one[:split] + b"I0000" + rest, one[split:], 2),
                            (one[:split], one[split:] + b"I0000" + rest, 2)):
            with self.subTest(n=n):
                result = measure(entry, done(out, CPU+b"\n"+err), replies=n)
                self.assertIsNone(result["broken"])
                self.assertAlmostEqual(20, result["passes"][0]["values"]["decode_tps"]["v"])
        with self.subTest("midnight"):
            early = b"I1231 23:59:54.500000   20000 litert_lm_lib.cc:429] " + one
            late = b"I0101 00:00:05.500000" + rest.split(b".500000",1)[1]
            result = measure(entry, done(late, CPU+b"\n"+early))
            self.assertAlmostEqual(20, result["passes"][0]["values"]["decode_tps"]["v"])

    def test_split_turn_before_two_streams(self):
        entry = mode("litert-lm", "android-arm64")
        one, two, tail = ANDROID.split(b"I0000")
        split = one.index(b"    Decode")
        last = two.replace(b"1792000016", b"1792000028").replace(b"10.24s", b"8s").replace(b"25.00", b"32.00")
        out = one[:split] + b"I0000" + last
        err = one[split:] + b"I0000" + two + b"I0000" + tail
        result = measure(entry, done(out, CPU+b"\n"+err), replies=3)
        self.assertEqual([True]*3, [p["counts"] for p in result["passes"]])
        for p, speed in zip(result["passes"], (20, 25, 32)):
            self.assertAlmostEqual(speed, p["values"]["decode_tps"]["v"])

    def test_bench(self):
        for platform, build, repeats in (("android-arm64","snapdragon",2), ("windows-x64","cpu",4)):
            entry = mode("llama.cpp", platform, build)
            phone = repeats == 2
            commands = llama_bench.commands(["llama-bench"], 1024, 256, repeats, phone)
            self.assertEqual(commands[0][1:], ["-p","1024","-n","0","-r","1" if phone else "4"])
            self.assertEqual(commands[1][1:], ["-p","0","-n","256","-d","1024","-r",str(repeats)])
            def test(p, d, rates, **more):
                row = dict(n_prompt=p, n_gen=d, n_depth=1024 if d else 0, n_threads=4, avg_ts=88, samples_ts=rates,
                           devices="none" if phone else "auto", n_gpu_layers=0 if phone else -1, backends="CPU")
                return done(b"FASTRPC_GET_DOMAINS[0]: ...\n"+json.dumps([dict(row, **more)], indent=2).encode())
            prompt = test(1024, 0, [115,128,160,154][:int(commands[0][-1])])
            def measured(**bad):
                decode = test(0, 256, [9,12,10,11][:repeats], **bad)
                return measure(entry, decode, repeats, tests=[prompt, decode])
            record = measured()
            self.assertEqual(record["context"], 1280)
            passes = record["passes"]
            self.assertEqual(passes[0]["role"], "after start-up")
            self.assertNotIn("prefill_tps", passes[0]["values"])
            self.assertEqual(passes[1]["values"]["prefill_tps"]["v"], 115)
            self.assertIn("12.0" if phone else "11.0", run.speeds(dict(replies=repeats), [record], ""))
            for bad in (dict(n_depth=0), dict(n_gen=255), dict(devices="CUDA0"), dict(samples_ts=[1]),
                        dict(n_threads=12), dict(n_threads=None), dict(n_threads=True)):
                self.assertTrue(measured(**bad)["broken"])
            decode = test(0, 256, [10]*repeats)
            self.assertIsNone(measure(entry,decode,repeats,tests=[prompt,decode],threads="4")["broken"])
            self.assertTrue(measure(entry,decode,repeats,tests=[prompt,decode],threads=12)["broken"])

    def test_steady_memory_of_a_bench(self):
        """It is the memory during the last decode. What the program held before it and while it ended does not count."""
        entry = mode("llama.cpp", "windows-x64", "cpu")
        row = dict(n_prompt=0, n_gen=256, n_depth=1024, n_threads=4, devices="auto", n_gpu_layers=-1, backends="CPU")
        prompt = done(json.dumps([dict(row, n_prompt=1024, n_gen=0, n_depth=0, samples_ts=[900]*4)]).encode())._replace(samples=[(1, 7)])
        out = b"warning: {}\n" + json.dumps([dict(row, samples_ts=[64, 64, 64, 256])]).encode()
        # The last decode took one second, from 19 to 20. The program ended at 22.
        decode = done(out[:-1] + b"\n]\n")._replace(ended=22, pieces=[(12, 1), (len(out) - 13, 20), (3, 22)],
                                                   samples=[(n / 4, 500 if n < 76 else 900 + n if n <= 80 else 30) for n in range(88)])
        record = measure(entry, llama_bench.together(prompt, decode), 4, tests=[prompt, decode])
        self.assertIsNone(record["broken"])
        self.assertEqual([None]*3 + [978], [p["values"].get("memory_steady_mb", {}).get("v") for p in record["passes"]])
        few = measure(entry, decode, 4, tests=[prompt, decode._replace(samples=decode.samples[::4])])
        self.assertEqual((None, set()), (few["broken"], {k for p in few["passes"] for k in p["values"]} & {"memory_steady_mb"}))

    def test_delayed_samples(self):
        entry = mode("llama.cpp", "android-arm64", "snapdragon")
        row = dict(n_prompt=0, n_gen=256, n_depth=1024, n_threads=4, samples_ts=[9], devices="none", n_gpu_layers=0)
        prompt = done(json.dumps([dict(row, n_prompt=1024, n_gen=0, n_depth=0, samples_ts=[115])]).encode())
        row, last = dict(row, n_depth=1023), dict(row, samples_ts=[12])
        def result(*rows, seconds=300, exit=0):
            decode = done(json.dumps(rows).encode())._replace(ended=seconds, exit=exit)
            return measure(entry, decode, tests=[prompt, decode], rests=240, threads=4)
        for rows in ([row], [dict(row, samples_ts=[9,12])], [row,last,row], [last,row], [last,last], [row,row],
                     [dict(row, n_prompt=1),last], [row,dict(last, n_gen=255)], [dict(row, n_depth=0),last],
                     [row,dict(last, devices="CUDA0")], [dict(row, n_threads=1),last],
                     [row,dict(last, n_threads=True)], [row,dict(last, samples_ts=[12,13])]):
            with self.subTest(rows=rows):
                record = result(*rows)
                self.assertTrue(record["broken"])
                self.assertFalse(any(p["counts"] or p["values"] for p in record["passes"]))
        for failed in (result(exit=1), result(row,last,seconds=239)):
            with self.subTest(reason=failed["broken"]):
                self.assertIn("--delay", failed["broken"])
                self.assertFalse(any(p["counts"] for p in failed["passes"]))
        record = result(row,last)
        self.assertIsNone(record["broken"])
        first, later = record["passes"]
        self.assertEqual([9,12], [p["values"]["decode_tps"]["v"] for p in (first,later)])
        self.assertNotIn("prefill_tps", first["values"])
        self.assertEqual(115, later["values"]["prefill_tps"]["v"])

    def test_windows_samples(self):
        logs = HERE.parent / "scripts/testdata/windows-native"
        pre, gen = [done((logs / f"llama-{phase}.console.txt").read_bytes()) for phase in ("prefill", "decode")]
        prompt, threads = llama_bench.samples(pre, (1024, 0, 0), 5, "auto")
        self.assertEqual((prompt[0],threads), (115.432,12))
        decode, threads = llama_bench.samples(gen, (0, 256, 1024), 2, "auto")
        self.assertEqual((decode[1],threads), (11.8195,4))
        part = lambda done, seconds, share: done._replace(started=0, ended=seconds, busy=share)
        for one, two, share in ((part(pre, 10, .1), part(gen, 30, .02), .04), (part(pre, 10, None), part(gen, 30, .02), None)):
            self.assertEqual(share, llama_bench.together(one, two).busy)      # the mean over both, as of a program that does both tests
        pair = llama_bench.together(pre._replace(gpu_others=20, ran_on=("0-3", "0-11")), gen._replace(gpu_others=0, ran_on=("0-11", "0-11")))
        self.assertEqual(("0-3", "0-11"), pair.ran_on)
        self.assertEqual(pair.gpu_others, 20)
        self.assertEqual((1, 2, 3), llama_bench.together(pre._replace(clock_mhz=(1, 2)), gen._replace(clock_mhz=(3,))).clock_mhz)
        self.assertIn(pre.out, pair.out)
        self.assertIn(gen.out, pair.out)


class LiteRT(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.book = run.read_lists.read(HERE/"lists")
        # A test that wants the short start before each launch asks for it.
        self.book["platforms"] = {k:r for k,r in self.book["platforms"].items() if r["setting"]!="start_before"}
        self.book["files"] = {}
        for key in ("one","two"):
            path = self.home / key
            path.write_bytes(key.encode())
            self.book["files"][key] = dict(id=key,kind="litertlm",model="qwen3-0.6b",facts=dict(bits="4"),**{"from":str(path)})
            self.book._locations["files",key] = "files.jsonl:1"

    def run_litert(self, start, *args, android=False, code=0, platform="windows-x64",
                   task="native-benchmark-1024x256", tag=None, processor="cpu", runtime="litert-lm", states=None):
        host = Mock(platform="android-arm64" if android else platform)
        system = {"mac-arm64":"macOS 27", "linux-x64":"Linux"}.get(platform, "Windows 11")
        host.facts.return_value = dict(machine="test",cores=4,system="Android 15" if android else system)
        host.state.return_value = {}
        host.state.side_effect = states
        host.put.side_effect = lambda path: path
        host.apart.side_effect = lambda path, program, prepares: path
        host.start.side_effect = lambda argv, *rest: start(argv)
        root = self.home/"results"
        with patch.dict(os.environ,BENCH_CACHE=str(self.home/"cache")), \
                patch.object(run,"Here",return_value=host), patch("iphone.phone",return_value=host), \
                patch.object(places,"LOCKS",self.home/"locks"), patch.object(run.read_lists,"read",return_value=self.book), \
                patch.object(run,"versions",return_value={tag or ("v0.21.0" if android else "0.21.0"):None}), \
                patch.multiple(run.releases,needed=lambda *a:{},fetch=lambda *a:self.home,mark=lambda *a:"sha256:"+"b"*64,
                               program_of=lambda *a:self.home/("litert_lm_advanced_main" if android else "python")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            status = run.main(["--into",str(root),"--runtime",runtime,"--task",task,
                               "--processor",processor,"--launches","1","--replies","2","--rest","0","--wait","0",
                               *(["--on","fake"] if android else []),*args])
        self.assertEqual(code,status,err.getvalue())
        self.limits = [c.args[3] for c in host.start.call_args_list]
        folder = max(root.iterdir(),key=lambda d:d.stat().st_mtime_ns)
        self.plan = json.loads((folder/"plan.json").read_bytes())
        return [json.loads(p.read_bytes()) for p in folder.glob("[0-9]*.json")]

    def package(self, argv):
        cache = Path(argv[argv.index("--cache-dir")+1])/"weights.xnnpack_cache"
        if argv[argv.index("--tokens")+1] == "1":
            cache.write_bytes(b"" if self.fault == "empty" else b"weights")
            return done(b"",CPU)
        log = f"XNNPack weight cache loaded from '{cache}'"
        if self.fault == "changed": cache.write_bytes(b"rebuilt weights")
        if self.fault == "built": log += "\nXNNPack weight cache: written to"
        if self.fault == "silent": log = ""
        if self.fault == "other": log = log.replace(cache.name,"other.xnnpack_cache")
        if self.fault == "missing": cache.unlink(missing_ok=True)
        row = dict(prompt_tokens=1024,reply_tokens=256,prefill_tps=1000,decode_tps=25,outside=dict(end_ms=11264))
        return done("".join(f"<<< reply {i} >>>\n{json.dumps(row)}\n" for i in (1,2)).encode(),CPU+b"\n"+log.encode())

    def test_room_for_weights(self):
        self.fault = ""
        with patch.dict(os.environ,BENCH_KEEP_FREE="41"), patch("shutil.disk_usage",return_value=SimpleNamespace(free=6*10**9)):
            record, = self.run_litert(self.package,"--file","one")
            self.assertEqual(record["kept_files"],"read")

    def test_disk_fills_in_preparation(self):
        disk = SimpleNamespace(free=6*10**9)
        def prepare(argv):
            disk.free = 4*10**9
            return done(b"",CPU)
        with patch.dict(os.environ,BENCH_KEEP_FREE="5"), patch("shutil.disk_usage",return_value=disk):
            self.assertFalse(self.run_litert(prepare,"--file","one",code=1))
        events, = self.home.glob("results/*/events.jsonl")
        history = list(map(json.loads,events.read_text().splitlines()))
        self.assertEqual(["prepared","closed"],[e["what"] for e in history])
        ready, closed = history
        self.assertEqual(("prepared","stopped"),(ready["what"],closed["how"]))
        self.assertIn("1 GB",closed["why"])

    def test_weights(self):
        for self.fault in ("","changed","built","silent","missing","empty","other"):
            with self.subTest(self.fault):
                start = Mock(side_effect=self.package)
                record, = self.run_litert(start,"--file","one",code=int(bool(self.fault)))
                self.assertEqual([not self.fault]*2,[p["counts"] for p in record["passes"]])
                if self.fault == "missing":
                    self.assertEqual(start.call_count, 2)  # Deleting the weights did not build them.

    def question(self, log, quote="", replies=2):
        row = dict(prompt_tokens=20, reply_tokens=20, prefill_tps=1000, decode_tps=25, first_s=.04, ended_s=.8)
        out = "".join(f"<<< reply {i} >>>\nA phone can answer offline because the model runs on its own chip.{quote}\n{json.dumps(row)}\n" for i in range(1,replies+1)).encode()
        return done(out,log)._replace(pieces=[(len(out),1)])

    def test_bad_start_that_writes_files(self):
        good = self.question(CPU)
        for fault, first in (("processor", self.question(GPU)),
                             ("missing reply", good._replace(out=good.out.split(b"<<< reply 2")[0])),
                             ("missing speed", good._replace(out=good.out.replace(b"decode_tps", b"unknown")))):
            with self.subTest(fault):
                def start(argv):
                    if argv[argv.index("--tokens")+1] == "1": return done(b"", CPU)
                    cache = Path(argv[argv.index("--cache-dir")+1]) / "program"
                    if cache.exists(): return good
                    cache.write_bytes(b"ready")
                    return first
                calls = Mock(side_effect=start)
                record, = self.run_litert(calls, "--file", "one", platform="mac-arm64", task="short-chat", code=1)
                self.assertEqual(calls.call_count, 2)
                self.assertFalse(any("left out" in note for note in record["notes"]))
                if fault == "processor":
                    self.assertIn("Asked for cpu", record["broken"])
                    self.assertFalse(any(p["counts"] for p in record["passes"]))

    def test_build_logged_before_replacement(self):
        def start(argv):
            if argv[argv.index("--tokens")+1] == "1": return done(b"", CPU)
            cache = Path(argv[argv.index("--cache-dir")+1]) / "program"
            if cache.exists():
                events = next((self.home / "results").glob("*/events.jsonl"))
                rows = [json.loads(line) for line in events.read_bytes().splitlines()]
                self.assertEqual([r["what"] for r in rows], ["prepared", "began", "prepared", "began"])
                self.assertEqual(rows[1]["launch"], rows[2]["launch"])
                self.assertIn("left out", rows[2]["why"])
                raise OSError("could not start")
            cache.write_bytes(b"ready")
            return self.question(CPU)
        self.assertEqual([], self.run_litert(start, "--file", "one", platform="mac-arm64", task="short-chat", code=1))

    def test_desktop_cache(self):
        self.book["runtimes"]["litert-lm"]["processors"]["gpu"].pop("seen")       # which card of a Windows computer ran: test_which_card_ran
        home = self.home / ("Cache files" if os.name == "nt" else r"C:\Users\A B\AppData\Local\Temp")
        home.mkdir()
        def start(argv):
            self.assertEqual(argv.count("--cache-dir"), 1)
            folder = Path(argv[argv.index("--cache-dir")+1])
            self.assertEqual(folder.parent, home)
            cache = folder / "weights.xnnpack_cache"
            prepare = argv[argv.index("--tokens")+1] == "1"
            starts.append((folder,prepare))
            log = CPU if processor == "cpu" else GPU
            if prepare:
                cache.write_bytes(b"ready")
                return done(b"",log)
            self.assertEqual(cache.read_bytes(), b"ready")
            log += f"\nXNNPack weight cache loaded from '{cache}'".encode()
            return self.question(log)

        for platform, processor, state in (("linux-x64","cpu",None), ("linux-x64","gpu",None),
                                           ("windows-x64","gpu",None), ("windows-x64","cpu","loaded"),
                                           ("windows-x64","cpu","unknown")):
            with self.subTest(platform=platform,processor=processor,state=state), \
                    patch.object(run,"TemporaryDirectory",return_value=contextlib.nullcontext(home)), \
                    patch("scripts.cpu_weights",create=True) as weights:
                starts = []
                weights.Launch.return_value.state.return_value = state
                failed = state == "unknown"
                record, = self.run_litert(start,"--file","one",platform=platform,processor=processor,
                                       task="short-chat",code=int(failed))
                self.assertTrue(self.plan["keep_litert"])
                folder = starts[0][0]
                self.assertEqual(starts, [(folder,True),(folder,False)])
                self.assertEqual(record["kept_files"], "read")
                self.assertEqual([p["counts"] for p in record["passes"]], [not failed]*2)
                if state:
                    weights.Launch.assert_called_once_with(folder)
                    check = weights.Launch.return_value.state
                    check.assert_called_once()
                    self.assertIn(f"XNNPack weight cache loaded from '{folder/'weights.xnnpack_cache'}'", check.call_args.args[0])
                else:
                    weights.Launch.assert_not_called()
                if failed: self.assertIn("CPU weight cache",record["broken"])

    def test_which_card_ran(self):
        """On Windows a launch of a program that does not say which GPU it uses counts only where one card did the work, and its record names the cards."""
        large, small = dict(name="Large", memory_mb=16000, seconds=3.5), dict(name="Small", memory_mb=128, seconds=0)
        for platform, cards, why in (("windows-x64", [large, small], None), ("windows-x64", [], "did not show which graphics card"),
                                     ("windows-x64", [large, dict(small, seconds=2)], "more than one graphics card: Large 3.5 s, Small 2 s."),
                                     ("windows-x64", [dict(small, seconds=4), dict(large, seconds=0)], "used Small, not Large."), ("linux-x64", [], None)):
            with self.subTest(platform=platform, cards=cards):
                record, = self.run_litert(lambda argv: self.question(GPU)._replace(cards=cards), "--file", "one", platform=platform, processor="gpu",
                                          task="short-chat", code=int(bool(why)))
                self.assertEqual(cards, record["state"].get("during", {}).get("cards", []))
                self.assertEqual([not why] * 2, [p["counts"] for p in record["passes"]])
                self.assertEqual(None if why else "gpu", record["processor"])
                if why: self.assertIn(why, record["broken"])
                else: self.assertIsNone(record["broken"])

    def test_incomplete_folder(self):
        folder = self.home / "saved"
        with self.subTest("missing"):
            self.assertEqual(run.kept_files({}, run.inside(folder), ""), "unknown")
        hidden = folder / "nested"
        hidden.mkdir(parents=True)
        self.assertEqual(run.inside(folder), {})
        scan = os.scandir

        def unreadable(path):
            if Path(path) == hidden:
                raise PermissionError(path)
            return scan(path)

        for visible in (False, True):
            if visible:
                (folder / "program").write_bytes(b"ready")
            before = run.inside(folder)
            (hidden / "weights").write_bytes(b"weights")
            with patch.object(os, "scandir", unreadable):
                after = run.inside(folder)
            with self.subTest(visible=visible):
                self.assertEqual(run.kept_files(before, after, ""), "unknown")
                self.assertEqual(run.kept_files(after, before, ""), "unknown")
            (hidden / "weights").unlink()

    def test_saved_files(self):
        def start(argv):
            folder = Path(argv[argv.index("--cache-dir")+1])
            cache = folder / "weights.xnnpack_cache"
            if argv[argv.index("--tokens")+1] == "1":
                cache.write_bytes(b"weights")
                if fault == "empty": (folder / "program").touch()
                return done(b"", CPU)
            if fault in ("replace", "rewrite"):
                stamp = cache.stat()
                if fault == "replace":
                    cache.rename(folder.parent / f"previous-{start_count.call_count}")
                cache.write_bytes(b"changed")
                os.utime(cache, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            log = f"XNNPack weight cache loaded from '{cache}'".encode()
            if fault == "other": log = log.replace(cache.name.encode(), b"other.xnnpack_cache")
            if fault == "silent": log = b""
            if fault == "build": log += b"\nXNNPack weight cache: written to disk"
            return self.question(CPU + b"\n" + log)

        for fault in ("", "empty", "replace", "rewrite", "silent", "other", "build"):
            if fault == "rewrite" and os.name == "nt": continue  # Windows reports creation time.
            with self.subTest(fault):
                start_count = Mock(side_effect=start)
                record, = self.run_litert(start_count, "--file", "one", platform="mac-arm64", task="short-chat")
                self.assertEqual(record["kept_files"] == "read", not fault)
                self.assertTrue(all(p["counts"] for p in record["passes"]))
                self.assertEqual(start_count.call_count, 3 if fault in ("replace", "rewrite") else 2)

    @unittest.skipIf(os.name == "nt", "Windows reports creation time.")
    def test_saved_gpu_files_with_a_new_change_time(self):
        # On a Mac a start that only reads the saved GPU program gives it a new change time. Its size and its time of writing stay.
        part = b"\nTotal 58 external tensors are used for delegate inputs and outputs"
        asked = b"\nInitializing WebGPU-based API from serialized data."
        loaded = b"\nInitialized InferenceContext from serialized data."
        def start(argv):
            starts.append(argv)
            saved = Path(argv[argv.index("--cache-dir")+1]) / "program.bin"
            if argv[argv.index("--tokens")+1] == "1":
                saved.write_bytes(b"saved")
                return done(b"", GPU)
            if fault == "written": saved.write_bytes(b"again")
            if fault == "another file": (saved.parent / f"more-{len(starts)}").write_bytes(b"new")
            saved.chmod(0o600 if len(starts) % 2 else 0o644)
            log = {"silent": b"", "built": 2*(part + asked), "one part built": 2*(part + asked) + loaded, "a part without a name built": part + 2*asked + loaded,
                   "a part without a name": part + 2*(asked + loaded)}.get(fault, 2*(part + asked + loaded))
            return self.question(GPU + log)

        for fault in ("", "a part without a name", "silent", "built", "one part built", "a part without a name built", "written", "another file"):
            with self.subTest(fault):
                starts = []
                record, = self.run_litert(start, "--file", "one", platform="mac-arm64", processor="gpu", task="short-chat")
                read = fault in ("", "a part without a name")
                self.assertEqual(record["kept_files"], "read" if read else "made")
                self.assertEqual(len(starts), 2 if read else 3)

    def test_windows_weights_built_after_preparation(self):
        def start(argv):
            cache = Path(argv[argv.index("--cache-dir")+1]) / "weights.xnnpack_cache"
            if argv[argv.index("--tokens")+1] == "1": return done(b"", CPU)
            if not cache.exists():
                cache.write_bytes(b"weights")
                return self.question(CPU + b"\nXNNPack weight cache: written to disk")
            return self.question(CPU + f"\nXNNPack weight cache loaded from '{cache}'".encode())
        record, = self.run_litert(start, "--file", "one", task="short-chat")
        self.assertEqual(record["kept_files"], "read")
        self.assertTrue(all(p["counts"] for p in record["passes"]))
        self.assertTrue(any("left out" in note for note in record["notes"]))

    def test_windows_weights_quoted_in_reply(self):
        def start(argv):
            cache = Path(argv[argv.index("--cache-dir")+1]) / "weights.xnnpack_cache"
            if argv[argv.index("--tokens")+1] == "1":
                cache.write_bytes(b"weights")
                return done(b"", CPU)
            reply = self.question(CPU, f"\nXNNPack weight cache loaded from '{cache}'")
            return reply._replace(out=reply.out.rsplit(b"\n{", 1)[0]) if cut else reply

        for cut in (False, True):
            with self.subTest(cut=cut):
                record, = self.run_litert(start, "--file", "one", task="short-chat", code=1)
                self.assertEqual(record["kept_files"], "unknown")
                self.assertIn("CPU weight cache", record["broken"])
                self.assertFalse(any(p["counts"] for p in record["passes"]))

    def short_starts(self):
        self.book["platforms"] = [*self.book["platforms"].values(), dict(machine="test", setting="start_before", value="same")]

    def test_folder_then_short_start_for_each_attempt(self):
        self.short_starts()
        order, calls = [], []
        def start(argv):
            tokens = int(argv[argv.index("--tokens")+1])
            order.append(tokens)
            calls.append(argv)
            if tokens > 1 and order.count(tokens) == 1:
                (Path(argv[argv.index("--cache-dir")+1])/"new").write_bytes(b"new")
            return self.question(CPU, replies=min(tokens,2))._replace(started=310*len(calls), ended=310*len(calls)+300)
        with patch.object(run.time, "sleep", side_effect=lambda n: order.append(("rest", n))), \
                patch.object(run, "wait_for", wraps=run.wait_for) as waits:
            records = self.run_litert(start, "--file", "one", "--launches", "2", "--rest", "6",
                                      platform="mac-arm64", task="short-chat")
        tokens = self.book["tasks"]["short-chat"]["tokens"]
        self.assertEqual(order, [1, ("rest", 5), 1, ("rest", 6), tokens, ("rest", 5),
                                 1, ("rest", 6), tokens, ("rest", 5), 1, ("rest", 6), tokens])
        self.assertEqual(waits.call_count, len(calls))
        self.assertEqual(calls[0], calls[1])
        for argv in calls:
            for option in ("--cache-dir", "--prompt-file"):
                self.assertEqual(argv[argv.index(option)+1], calls[0][calls[0].index(option)+1])
        self.assertEqual(len(records), 2)
        for record in records:
            self.assertEqual(record["start_before"], "same")
            self.assertEqual(record["started_before"], dict(runtime="litert-lm", release="0.21.0",
                                                           file="one", counted=False, seconds=10.0))
        self.assertEqual(sum("It is left out" in str(r["notes"]) for r in records), 1)

    def test_interrupted_retry_stays_owed(self):
        self.short_starts()
        starts = []
        def start(argv):
            starts.append(argv[argv.index("--tokens")+1])
            if starts[-1] != "1":
                (Path(argv[argv.index("--cache-dir")+1])/"new").write_bytes(b"new")
            if len(starts) == 4: raise KeyboardInterrupt
            return self.question(CPU)
        records = self.run_litert(start, "--file", "one", platform="mac-arm64", task="short-chat", code=130)
        self.assertFalse(records)
        folder = self.home/"results"/self.plan["sitting"]
        debt = run.plan.owed(self.plan, [folder])["g1"]
        self.assertEqual((debt["state"], debt["tries"]), ("owed", 0))

    def test_a_pair_that_is_made_again_starts_the_same_two_commands(self):
        self.book["files"]["one"]["kind"] = "gguf"
        calls = []
        def start(argv):
            p, n, r = (int(argv[argv.index(option)+1]) for option in ("-p","-n","-r"))
            calls.append(argv)
            obj = dict(n_prompt=p, n_gen=n, n_depth=1024 if n else 0, n_threads=4, samples_ts=[20]*r, backends="CPU", n_gpu_layers=-1, devices="auto")
            return done(json.dumps([obj]).encode())._replace(started=5*len(calls), ended=5*len(calls)+1)
        with patch.object(run, "too_busy", side_effect=["Other programs were busy.", None]):
            record, = self.run_litert(start, "--file", "one", "--wait", "1", runtime="llama.cpp", tag="b13368")
        self.assertEqual(calls[:2], calls[2:])
        self.assertFalse(any("&&" in argv for argv in calls))
        self.assertEqual(record["command"].count("&&"), 1)
        self.assertIsNone(record["broken"])

    def test_only_prefill_before_a_pair(self):
        self.book["files"]["one"]["kind"] = "gguf"
        self.book["platforms"] = [dict(machine="test", setting="start_before", value="same")]
        for device in ("auto", "CUDA0"):
            calls = []
            def start(argv):
                p, n, r = (int(argv[argv.index(option)+1]) for option in ("-p","-n","-r"))
                calls.append((p,n,r))
                obj = dict(n_prompt=p, n_gen=n, n_depth=1024 if n else 0, n_threads=4,
                           samples_ts=[20]*r, backends="CPU", n_gpu_layers=-1, devices=device if r==1 else "auto")
                return done(json.dumps([obj]).encode())._replace(started=5*len(calls), ended=5*len(calls)+1)
            record, = self.run_litert(start, "--file", "one", runtime="llama.cpp", tag="b13368")
            self.assertEqual(calls, [(1024,0,1), (1024,0,2), (0,256,2)])
            self.assertEqual(record["started_before"]["seconds"], 4)
            self.assertEqual(record.get("start_before"), "same" if device=="auto" else None)

    def test_a_short_start_has_the_time_to_read_a_long_prompt(self):
        self.book["files"]["one"]["kind"] = "gguf"
        self.short_starts()
        def start(argv):
            p, n, r = (int(argv[argv.index(option)+1]) for option in ("-p","-n","-r"))
            obj = dict(n_prompt=p, n_gen=n, n_depth=self.length if n else 0, n_threads=4, samples_ts=[20]*r, backends="CPU", n_gpu_layers=-1, devices="auto")
            return done(json.dumps([obj]).encode())
        for self.length, low, high in ((1024, 80, 90), (31744, 690, 700)):
            self.run_litert(start, "--file", "one", runtime="llama.cpp", tag="b13368", task=f"native-benchmark-{self.length}x256")
            quick, *whole = self.limits
            self.assertTrue(low < quick < high < min(whole), self.limits)

    def test_phone_id_does_not_apply_start_before(self):
        self.book["platforms"] = [dict(machine="test", setting="start_before", value="same")]
        calls = []
        def start(argv):
            calls.append(argv)
            return done(ANDROID, CPU)
        record, = self.run_litert(start, "--file", "one", android=True)
        self.assertNotIn("start_before", self.plan)
        self.assertNotIn("start_before", record)
        self.assertEqual(len(calls), 2)  # Android's own preparation
        self.assertFalse(record["started_before"]["counted"])
        self.assertEqual(record["started_before"]["file"], "one")

    def test_kept_files(self):
        starts = []
        def start(argv):
            cache = Path(argv[argv.index("--cache-dir")+1]) if "--cache-dir" in argv else None
            prepare = argv[argv.index("--tokens")+1] == "1"
            starts.append((cache, prepare))
            if prepare:
                self.assertNotIn("--rest", argv)
                self.assertTrue(cache.is_dir())
                (cache/"weights").write_bytes(b"prepared")
                return done(b"", CPU)
            if cache: self.assertTrue((cache/"weights").exists())
            return self.question(CPU)
        def ask(*args, **kw):
            starts.clear()
            return self.run_litert(start,"--file","one",*args,platform="mac-arm64",task="short-chat",**kw)
        with patch.object(run,"now",return_value="2026-04-04T12:00:00+00:00"), \
                patch.object(run,"TemporaryDirectory",return_value=contextlib.nullcontext(self.home)):
            shipped, self.book["platforms"] = self.book["platforms"], []
            old, = ask()
            before = self.plan
            (self.home/"results").rename(self.home/"original")
            for patterns in ([], ["short-chat*"]):
                self.book["platforms"] = [dict(machine="kind:Mac",setting=k,value=v) for k,v in
                                          (("keep_litert",False),("reply_wait",0),("first_text",patterns))]
                self.assertEqual([old],ask())
                self.assertEqual(before,self.plan)
                (self.home/"results").rename(self.home/("reader" if patterns else "off"))
        self.assertEqual(starts, [(None,False)])
        self.assertNotIn("keep_litert", self.plan)
        self.assertIn(":nocache", old["way"]["replies"])
        self.book["platforms"] = [dict(machine="kind:Mac",setting="keep_litert",value=True)]
        records = ask("--launches","2")
        folder = starts[0][0]
        self.assertEqual(starts, [(folder,True),(folder,False),(folder,False)])
        self.assertEqual(["read","read"],[r["kept_files"] for r in records])
        self.assertNotIn("kept_files",old)
        self.assertFalse(folder.exists())      # gone with the set
        self.assertTrue(self.plan["keep_litert"])
        for r in records:
            self.assertNotIn(":nocache",r["way"]["replies"])
            self.assertNotIn("--rest",r["command"])
            self.assertEqual(old["passes"],r["passes"])
            self.assertNotIn(str(self.home),json.dumps(r))
        self.book["platforms"].append(dict(machine="kind:Mac",setting="reply_wait",value=.2))
        r, = ask()
        self.assertEqual(folder.name, starts[-1][0].name)
        self.assertEqual(r["command"][r["command"].index("--rest")+1],"0.2")
        # The first start that is measured has to make a file after all, or to write one again. Or every start does.
        ready, made = start, []
        for name, most in (("program",1),("weights",1),("weights",9)):
            made.clear()
            def start(argv):
                done = ready(argv)
                if argv[argv.index("--tokens")+1]!="1" and len(made)<most:
                    made.append((Path(argv[argv.index("--cache-dir")+1])/name).write_bytes(b"prepared"))
                return done
            first, second = sorted(ask("--launches","2"),key=lambda r: r["start"])
            self.assertEqual([True,False,False,False],[prepare for _,prepare in starts])
            self.assertEqual(["read" if most==1 else "made"]*2,[first["kept_files"],second["kept_files"]])
            self.assertEqual([[True,True]]*2,[[p["counts"] for p in r["passes"]] for r in (first,second)])
            self.assertEqual([True,False],[any("It is left out" in n for n in r["notes"]) for r in (first,second)])
        def start(argv):
            weights = Path(argv[argv.index("--cache-dir")+1])/"weights"
            weights.write_bytes(b"")
            done = ready(argv)
            weights.unlink()
            return done
        self.assertEqual(["none"],[r["kept_files"] for r in ask()])      # an engine that keeps nothing
        # A start that was cut: the next one begins with a new folder that a start of its own fills.
        def start(argv):
            done = ready(argv)
            return done._replace(exit=1) if len(starts)==2 else done
        ask("--launches","2",code=1)
        self.assertEqual([True,False,True,False],[prepare for _,prepare in starts])
        self.assertEqual(2,len({path for path,_ in starts}))
        # The start that takes the place of a left out one is cut. In the new folder the first start builds again, and is left out again.
        def start(argv):
            done = ready(argv)
            if argv[argv.index("--tokens")+1]!="1" and sum(not prepare for _,prepare in starts) in (1,3):
                (Path(argv[argv.index("--cache-dir")+1])/"program").write_bytes(b"prepared")
            return done._replace(exit=1) if len(starts)==3 else done
        waits = iter([["busy"]]*9)
        with patch.object(run,"wait_for",lambda *_: ({},next(waits)[:])):
            first, second = sorted(ask("--launches","2",code=1),key=lambda r: r["start"])
        self.assertEqual([True,False,False,True,False,False],[prepare for _,prepare in starts])
        self.assertEqual(["made" if first["broken"] is None else "read","read"],["read",second["kept_files"]])
        self.assertEqual(1,second["notes"].count("busy"))
        self.assertIsNone(second["broken"])
        start = ready
        self.book["platforms"] = shipped
        ask()
        self.assertTrue(self.plan["keep_litert"])
        self.assertNotIn("reply_wait", self.plan)
        ask(tag="0.22.0")
        self.assertNotEqual(folder.name, starts[-1][0].name)
        ask("two")
        self.assertEqual(len({path for path,_ in starts}),2)
        with patch.dict(os.environ,BENCH_KEEP_FREE="41"), patch("shutil.disk_usage",return_value=SimpleNamespace(free=5*10**9)):
            self.assertEqual(ask(code=1),[])
            self.assertFalse(starts)

    def test_mac_wait_is_optional(self):
        mine = self.home / "mine/lists"
        mine.mkdir(parents=True)
        (mine / "platforms.jsonl").write_text('{"machine":"kind:Mac","setting":"reply_wait","value":0.2}\n')
        ask = run.preview(runtime=["litert-lm"], processor=["cpu"], file=["one"], task=["short-chat"], replies=2)
        facts = dict(machine="test", cores=4, system="macOS 27")
        def plan():
            return run.make_plan(ask, facts, "mac-arm64", self.book, {"litert-lm":{"0.21.0":None}})[1]
        self.assertNotIn("reply_wait", plan())
        self.book["platforms"] = run.read_lists.read(HERE/"lists", mine)["platforms"]
        self.assertEqual(plan()["reply_wait"], .2)

    def test_text_for_one_file(self):
        self.book["files"]["two"]["facts"]["prompt"] = "text"
        self.fault = ""
        def start(argv):
            if "--prompt-file" in argv:
                self.assertEqual(run.native_text(1024),Path(argv[argv.index("--prompt-file")+1]).read_text())
            return self.package(argv)
        records = self.run_litert(start,"--file","one","two")
        expected = {key:"sha256:"+sha256(text.encode()).hexdigest() for key,text in [("one",""),("two",run.native_text(1024))]}
        self.assertEqual(expected,{r["file"]["id"]:r["prompt_mark"] for r in records})
        self.assertEqual(expected,{q["file"]:q["prompt_mark"] for q in (r["asked"] for r in self.plan["rows"])})
        path = self.home/"plan.json"
        path.write_text(json.dumps(self.plan))
        again = self.run_litert(start,"--plan",str(path))
        self.assertEqual(expected,{r["file"]["id"]:r["prompt_mark"] for r in again})

    def test_android_native_rest(self):
        fixed = "native-benchmark-1024x256"
        questions = ["short-chat", fixed]
        ask = run.preview(runtime=["litert-lm"], processor=["cpu"], file=["one"], task=questions,
                          launches=1, replies=2, rest=17)
        facts = dict(machine="test", cores=4, system="Android 15")
        _, doc = run.make_plan(ask, facts, "android-arm64", self.book, {"litert-lm":{"v0.21.0":None}})
        self.assertEqual(doc["rest"], 17)
        waits = {q["task"]:q["settings"].get("rest") for q in (r["asked"] for r in doc["rows"])}
        self.assertEqual(waits, {"short-chat":120, fixed:120})
        for tag, seconds in (("v0.20.2",0), ("v0.21.0",120)):
            # The start that prepares the engine heats the battery too, so the sitting's temperature is the one before it.
            states = [dict(battery_c=c) for c in (26,27.5,30)]
            record, = self.run_litert(lambda argv: done(ANDROID,CPU),"--file","one",android=True,tag=tag,states=states)
            self.assertNotIn("battery_warmer", record["state"]["before"])
            self.assertEqual(record["settings"]["rest"], seconds)
            self.assertEqual(["--sleep_between_iterations=120s"] if seconds else [],
                             [word for word in record["command"] if word.startswith("--sleep_between_iterations=")])

    def test_android_bench(self):
        self.book["files"]["one"]["kind"] = "gguf"
        row = dict(n_threads=4, devices="auto", backends="CPU", n_gpu_layers=-1)
        def start(argv):
            tests = ([dict(row, n_prompt=0, n_gen=256, n_depth=d, samples_ts=[v]) for d,v in ((1023,9),(1024,12))]
                     if "-d" in argv else [dict(row, n_prompt=1024, n_gen=0, samples_ts=[115])])
            return done(json.dumps(tests).encode())
        states = [dict(battery_c=26), dict(battery_c=30, warm="still hot"), dict(battery_c=30)]
        with patch.object(run.time, "sleep") as sleep:
            record, = self.run_litert(start,"--file","one","--rest","17",android=True,tag="b13642",runtime="llama.cpp",states=states)
        sleep.assert_called_once_with(17)       # only before the launch
        self.assertIn("still hot", record["notes"])
        self.assertFalse(any("Battery" in message for message in record["notes"]))
        command = record["command"]
        at = command.index("&&")
        self.assertEqual(command[at-6:at], ["-p","1024","-n","0","-r","1"])
        self.assertNotIn("--delay", command[:at])
        self.assertEqual(command[-10:], ["-p","0","-n","256","-d","1023,1024","-r","1","--delay","120"])
        self.assertEqual(record["settings"]["rest"], 120)
        self.assertEqual(record["passes"][1]["values"]["decode_tps"]["v"], 12)
        for phone, suffix in ((True, ["-p","0","-n","256","-d","1022,1023,1024","-r","1","--delay","7"]),
                              (False, ["-p","0","-n","256","-d","1024","-r","3"])):
            _, decode = llama_bench.commands(["bench"],1024,256,3,phone,7)
            self.assertEqual(decode, ["bench", *suffix])

    def test_delegation(self):
        fallback = b"WARNING: delegates/ynnpack/dispatch.cc:42: YNNPACK disabled\n"+CPU.splitlines()[1]
        inner = CPU.replace(b"2 (decode)", b"31 (odml.rms_norm.impl_31)", 1)
        for setting, log, code in (("1",CPU,0),("1",fallback,1),("0",fallback,0),("0",CPU,1),
                                   ("1",inner,0),("0",inner,1),("1",CPU.replace(b"284",b"0"),1),
                                   ("1",CPU.replace(b"1921",b"0"),1)):
            with self.subTest(setting=setting, log=log):
                record, = self.run_litert(lambda argv: done(ANDROID,log),"--file","one","--fact","ynnpack="+setting,"rest=0",
                                       android=True,code=code)
                self.assertEqual("on" if log in (CPU,inner) else "off",record["settings"]["ynnpack"])
                self.assertEqual([not code]*2,[p["counts"] for p in record["passes"]])


if __name__ == "__main__":
    unittest.main()
