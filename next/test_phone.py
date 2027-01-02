"""Use the stand-in's adb transport, storage and engine in a temporary phone."""
import hashlib
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import phone
import places

TOOLS = Path(__file__).resolve().with_name("standin")
ADB = TOOLS / "adb"
ODD = "an 'odd' \"$value\";\nnext line"
# For a program that has to be seen while it runs. It waits for the phone's looks and not for a time, because a busy computer looks late.
# The phone writes one line for each look into a file of its folder.
LOOKS = """import os, sys, time
from pathlib import Path
def looks(more, root="."):
    def count():
        return sum(not line.startswith("cores") for file in Path(root).glob(".peak-*") for line in file.read_text().splitlines())
    end = count() + more
    while count() < end: time.sleep(.01)
"""
# The stand-in runs Python files for commands it doesn't implement. Supply
# Linux's own shell and utilities so the device scripts run unchanged.
UTILITY = """
import json, os, sys
from pathlib import Path
cmd = Path(sys.argv[0]).name
args = [s.replace('/data/local/tmp', str(Path.cwd()), 1)
        if s.startswith('/data/local/tmp/') else s for s in sys.argv[1:]]
if cmd == "sh" and args[:1] == ["-c"]:
    if os.getenv("PHONE_SCRIPTS"):
        with open(os.environ["PHONE_SCRIPTS"], "a", encoding="utf-8") as log:
            print(json.dumps(sys.argv[2:]), file=log)
    if os.getenv("MKSH_STATUS"):
        args[1] = args[1].replace('code=$?', 'code=$?; [ "$code" != 137 ] || code=265')
os.execvp(cmd, [cmd, *args])
"""


def in_process_adb(adb=ADB, command=str(ADB)):
    # Avoid a fresh interpreter per file operation. Launches still go
    # through Popen, including the actual adb process and its pipes.
    main = runpy.run_path(str(adb))["main"]
    run = subprocess.run

    def invoke(cmd, **kwargs):
        if cmd[0] != command:
            return run(cmd, **kwargs)
        cwd, argv = Path.cwd(), sys.argv
        try:
            with redirect_stdout(io.StringIO()) as out, patch.object(os, "execvp") as execute:
                main(cmd[1:])
                if execute.called:
                    return run(execute.call_args.args[1], **kwargs)
                return subprocess.CompletedProcess(cmd, 0, out.getvalue().encode(), b"")
        except (SystemExit, OSError) as exc:
            return subprocess.CompletedProcess(cmd, 1, b"", str(exc).encode())
        finally:
            sys.argv = argv
            os.chdir(cwd)

    return patch.object(subprocess, "run", invoke)


class Selection(unittest.TestCase):
    def test_refusals(self):
        for rows, words in [("", "no matching phone"), ("one device\ntwo device", r"several phones\. Name one with --on"),
                            ("one offline", "offline.*unlock the phone and allow this computer"),
                            ("one unauthorized", "unauthorized.*unlock the phone and allow this computer")]:
            with self.subTest(rows=rows), patch.object(phone.Phone, "_call", return_value="List\n" + rows):
                with self.assertRaisesRegex(RuntimeError, "phone.py:1: adb devices shows " + words):
                    phone.Phone()


@unittest.skipUnless(sys.platform.startswith("linux"), "the device scripts use Linux /proc and setsid")
class Android(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.host = Path(temp.name)
        self.device = self.host / "phone"
        self.root = self.device / phone.ROOT.lstrip("/")
        self.root.parent.mkdir(parents=True)
        for name in ("sh", "mv", "nproc"):
            (self.root.parent / name).write_text(UTILITY, encoding="utf-8")
        programs = self.host / "bin"
        programs.mkdir()
        (programs / "ln").write_text(f"#!/bin/sh\n[ \"$1\" = -s ] && exec {shutil.which('ln')} \"$@\"\necho 'ln: cannot create hard link: Permission denied' >&2\nexit 1\n", encoding="utf-8")
        (programs / "ln").chmod(0o755)
        env = patch.dict(os.environ, STANDIN_PHONE=str(self.device), STANDIN_ADB="", STANDIN_TROUBLE="", PATH=f"{programs}:{os.environ['PATH']}")
        env.start()
        self.addCleanup(env.stop)
        adb = in_process_adb()
        adb.start()
        self.addCleanup(adb.stop)
        locks = patch.object(places, "LOCKS", self.host / "locks")
        locks.start()
        self.addCleanup(locks.stop)
        self.p = phone.Phone(adb=ADB)
        self.addCleanup(self.p.release)

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_fixed_scripts(self):
        def life(n):
            log = self.host / f"scripts{n}"
            with patch.dict(os.environ, PHONE_SCRIPTS=str(log)):
                self.again()
                self.p.state()
                owner = self.p._owner
                old = self.model(f"old {n}", bytes(100 + n))
                path = self.p.put(old)
                self.assertEqual(path, self.p.put(old))
                self.again()
                self.assertEqual(path, self.p.put(old))
                copy = self.device / path.lstrip("/")
                os.utime(copy.parent, (n, n))
                self.again()
                first, second = [self.model(f"猫 '{n}'-{i:05}-of-00002.gguf", bytes(n + i)) for i in (1, 2)]
                model = self.p.apart(self.p.put(first), phone.ROOT + f"/build{n}/engine")
                self.assertEqual(second.read_bytes(), (self.device / model.lstrip("/")).with_name(second.name).read_bytes())
                commands = [["test", "-r", model], ["test", "!", "-r", model]]
                for code, command in enumerate(commands):
                    self.assertEqual(code, self.p.start(command, {}, phone.ROOT, 15).exit)
                shell = self.p._shell
                def disk(cmd, *args, **kw):
                    if cmd == "df":
                        return f"data 9000000 6000000 {2097152 if copy.exists() else 3000000} 66% /data"
                    return shell(cmd, *args, **kw)

                with patch.object(self.p, "_shell", disk), redirect_stdout(io.StringIO()):
                    self.p.put(self.model(f"next{n}", bytes(100 + n)))
                self.assertFalse(copy.exists())
                self.clean()
                self.p.release()
            calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            self.assertIn(owner, [word for _, *args in calls for word in args])
            self.assertEqual(commands, [args[args.index("env") + 1:] for script, *args in calls if script == phone.RUN])
            for script, *args in calls:
                if script != phone.RUN:
                    self.assertFalse(any(model in word for word in args))
                    self.assertNotIn("env", args)
                    self.assertNotIn("test", args)
            return {script for script, *_ in calls}

        scripts = life(1)
        self.assertSetEqual(scripts, life(9))
        named = {k: v for k, v in vars(phone).items() if k.isupper() and isinstance(v, str) and "\n" in v}
        self.assertSetEqual(set(named.values()), scripts)
        self.assertEqual(len(named), len(scripts))
        for name, script in named.items():
            with self.subTest(script=name):
                # Only setsid in the launcher can take a command from the argument list.
                script = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
                self.assertEqual(int(name == "RUN"), script.count('setsid "$@"'))
                self.assertNotRegex(script, r'''(?:^|[;&|({\n]|\b(?:if|then|else|do|exec|command))\s*(?:["']?(?:\./)?\$[\w@{*]|\.\s)''')
                self.assertNotRegex(script, r'\b(?:sh|bash|mksh|eval|source|env|xargs)\b')

    def test_lock_changed_before_copy(self):
        self.p._read()
        owner, = (self.root / "lock").iterdir()
        os.utime(owner, (1, 1))
        other = phone.Phone(adb=ADB)
        self.addCleanup(other.release)
        with self.assertRaisesRegex(RuntimeError, "lock.*adb shell ls"):
            self.p.put(self.model("model"))
        self.assertFalse(list(self.root.glob(".partial-*")))

    def test_keep_good_preparation(self):
        path = self.model("file")
        program = phone.ROOT + "/0123/main"
        file = self.p.apart(self.p.put(path), program)
        self.assertEqual(0, self.p.start(["cp", file, file + ".good"], {}, phone.ROOT, 15).exit)
        base = self.device / file.lstrip("/")
        personal = base.with_suffix(".notes")
        personal.write_text("mine")
        script = 'echo half >"$1.prepared"; exit 3'
        self.assertEqual(3, self.p.start(["sh", "-c", script, "prepare", file], {}, phone.ROOT, 15).exit)
        self.again()
        self.assertEqual(file, self.p.apart(self.p.put(path), program))
        self.assertEqual(path.read_bytes(), base.with_suffix(".good").read_bytes())
        self.assertFalse(base.with_suffix(".prepared").exists())
        self.clean()
        self.assertEqual("mine", personal.read_text())

    def test_gemma4_prompt(self):
        import engines
        cpu = json.loads((TOOLS.parent / "lists/runtimes/executorch.json").read_bytes())
        entry = engines.for_file(engines.on(cpu, self.p.platform), {"from":"gemma-4-E2B.pte"}, "v1.7.0")
        question = ODD + "\r\n猫の話をして。 {prompt}\n"
        values = dict(file="a model.pte", tokenizer="tokenizer.json", prompt=question, tokens=32, replies=2)
        cmd, env = engines.command(entry, phone.ROOT, values, {}, "cpu")
        script = "import json, sys; print(json.dumps(sys.argv[1:]))"
        done = self.p.start([sys.executable, "-c", script, *cmd[1:]], env, phone.ROOT, 15)
        self.assertEqual(0, done.exit)
        received = json.loads(done.out)
        self.assertEqual(cmd[1:], received)
        self.assertEqual(question, received[received.index("--prompt") + 1])

    def test_snapshot(self):
        import engines
        import fetch
        snap = self.host / "snapshots/commit"
        snap.mkdir(parents=True)
        blobs = self.host / "blobs"
        blobs.mkdir()
        names = [f"猫 'big'-0000{i}-of-00002.gguf" for i in (1, 2)]
        for i, name in enumerate([*names, "a '猫'.pte", "words.json", "a '猫'.litertlm"]):
            blob = blobs / hashlib.sha256(bytes(i)).hexdigest()
            blob.write_bytes(bytes(i))
            (snap / name).symlink_to(Path("../../blobs") / blob.name)
        folder = self.host / "link"
        folder.symlink_to(snap)
        remote = self.device / self.p.put(folder).lstrip("/")
        self.assertEqual(sorted(os.listdir(remote)), sorted(os.listdir(snap)))
        for runtime, name, flag in (("litert-lm", "a '猫'.litertlm", "--model_path="),
                                    ("executorch", "a '猫'.pte", "--model_path"), ("llama.cpp", names[0], "-m")):
            entry = json.loads((TOOLS.parent / f"lists/runtimes/{runtime}.json").read_bytes())
            entry = engines.on(entry, self.p.platform)
            program = phone.ROOT + "/0123/" + entry["programs"][self.p.platform]["program"]
            def copy(key):
                return self.p.apart(self.p.put(snap / key, fetch.mark_of(snap / key)), program)
            file = copy(name)
            values = dict(file=file, tokenizer=copy("words.json"), program=program, prompt_file="q", chat_file="c", tokens=32, replies=1)
            cmd, env = engines.command(entry, phone.ROOT + "/0123", values, {}, "cpu")
            if flag.endswith("="):
                self.assertIn(flag + file, cmd)
            else:
                self.assertEqual(file, cmd[cmd.index(flag) + 1])
            if runtime == "executorch":
                token = self.device / cmd[cmd.index("--tokenizer_path") + 1].lstrip("/")
                self.assertEqual(("words.json", bytes(3)), (token.name, token.read_bytes()))
            target = self.device / file.lstrip("/")
            self.assertEqual((name, (snap / name).read_bytes()), (target.name, target.read_bytes()))
        self.assertEqual(bytes(1), target.with_name(names[1]).read_bytes())
        self.again()
        with patch.dict(os.environ, STANDIN_ADB="full"):
            self.assertEqual(file, copy(names[0]))
        other = self.p.apart(self.p.put(snap / names[0]), phone.ROOT + "/4567/server")
        self.assertNotEqual(file, other)
        self.clean()
        self.assertFalse(target.parent.exists())

    def test_release(self):
        source = self.host / "a release"
        for i in range(6):
            folder = source / f"dir{i}"
            folder.mkdir(parents=True)
            for j in range(15):
                (folder / f"lib{j:02}.so").write_bytes(bytes([i, j]))
        with patch.object(self.p, "_call", wraps=self.p._call) as calls:
            path = self.p.put(source)
            self.assertLessEqual(calls.call_count, 25)
            pushes = [c.args for c in calls.call_args_list if c.args[0] == "push"]
            self.assertEqual(6, len(pushes))
            for _, *files, dest in pushes:
                self.assertEqual(15, len(files))
                self.assertTrue(dest.endswith("/"))
                self.assertTrue(all(Path(f).is_absolute() and Path(f).parent.name == Path(dest).name for f in files))
            calls.reset_mock()
            self.assertEqual(path, self.p.put(source))
            self.assertEqual(1, calls.call_count)
        # A later occupant of the old staging folder is outside this copy.
        old = self.device / pushes[-1][-1].lstrip("/")
        old.mkdir(parents=True)
        (old / "lib00.so.new").write_bytes(b"mine")
        self.again()
        with patch.object(self.p, "_call", wraps=self.p._call) as calls:
            self.assertEqual(path, self.p.put(source))
            self.assertEqual(2, calls.call_count)
        remote = self.device / path.lstrip("/")
        self.assertEqual(phone.program_files(source)[1], phone.program_files(remote)[1])
        self.assertTrue(all(os.access(f, os.X_OK) for f in remote.rglob("*.so")))
        self.clean()
        self.assertFalse(remote.exists())
        self.assertEqual(b"mine", (old / "lib00.so.new").read_bytes())

    def test_interrupted_group(self):
        source = self.host / "release"
        for sub in ("bin", "lib"):
            (source / sub).mkdir(parents=True)
            for name in ("a", "b", "c"):
                (source / sub / name).write_bytes(b"ours")
        replace = os.replace
        def stop(src, dst):
            if dst.name == "b" and dst.parent.name == "lib":
                raise KeyboardInterrupt
            replace(src, dst)
        with patch.object(os, "replace", stop), self.assertRaises(KeyboardInterrupt):
            self.p.put(source)
        stage, = self.root.glob(".partial-*")
        self.assertEqual(b"ours", (stage / "lib/b.new").read_bytes())
        (stage / "lib/b.new").write_bytes(b"ou")
        others = {"c": b"ours", "c.new": b"mine", "a.new": b"mine"}
        for name, data in others.items():
            (stage / "lib" / name).write_bytes(data)
        # An older reader only accepts lists of stamps or nulls.
        rows = [json.loads(s) for s in (self.root / ".kept").read_text().splitlines() if s]
        old = [r["files"] for r in rows if r["folder"] == stage.name and
               all(v is None or isinstance(v, list) for v in r["files"].values())]
        self.assertEqual({}, old[-1])
        self.p._kept = None
        self.again()
        self.assertEqual(set(others), set(os.listdir(stage / "lib")))
        self.assertFalse((stage / "bin").exists())
        copy = self.device / self.p.put(source).lstrip("/")
        self.assertEqual(phone.program_files(source)[1], phone.program_files(copy)[1])
        self.clean()
        self.assertEqual(others, {f.name: f.read_bytes() for f in (stage / "lib").iterdir()})

    def test_long_groups(self):
        source = self.host / ("long path " * 20) / ("release " * 18)
        source.mkdir(parents=True)
        local = self.host / "other path"
        local.mkdir()
        for i in range(90):
            name = f"lib {i} " + "猫" * 64
            (source / name).write_bytes(bytes([i]))
            (local / name).write_bytes(bytes([i]))
        run = subprocess.run
        pushes = []
        def wrapper(cmd, **kw):
            self.assertLess(len(subprocess.list2cmdline(cmd).encode("utf-16-le")), 65534)
            if "push" in cmd:
                first = cmd.index("push") + 1
                paths = cmd[first:-1]
                pushes.append(len(paths))
                self.assertTrue(cmd[-1].endswith("/"))
                cmd = cmd[:first] + [str(local / Path(path).name) for path in paths] + cmd[-1:]
            return run(cmd, **kw)
        with patch.object(phone, "os", wraps=os) as windows, patch.object(subprocess, "run", wrapper):
            windows.name = "nt"
            remote = self.p.put(source)
            self.assertGreater(len(pushes), 1)
            self.assertEqual(90, sum(pushes))
            self.again()
            self.assertEqual(remote, self.p.put(source))
            self.assertEqual(90, sum(pushes))
            self.clean()
        self.assertFalse((self.device / remote.lstrip("/")).exists())

    def test_command_bytes(self):
        run = subprocess.run
        sizes = []
        def watch(cmd, **kw):
            if cmd[0] == str(ADB) and ("shell" in cmd or "push" in cmd):
                sizes.append(len(subprocess.list2cmdline(cmd).encode()) + 1)
            return run(cmd, **kw)

        prefix = "猫, '" * 28
        first, *rest = [self.model(f"{prefix}-{i:05}-of-00050.gguf", bytes(i)) for i in range(1, 51)]
        program = phone.ROOT + "/0123/main"
        with patch.object(subprocess, "run", watch):
            base = self.p.put(first)
            file = self.p.apart(base, program)
            folder = self.device / Path(file).parent.relative_to("/")
            self.assertEqual(rest[-1].read_bytes(), (folder / rest[-1].name).read_bytes())
            self.assertEqual(0, self.p.start(["cp", file, file + ".good"], {}, phone.ROOT, 10).exit)
            self.again()
            with patch.dict(os.environ, STANDIN_ADB="full"):
                self.assertEqual(file, self.p.apart(self.p.put(first), program))
            self.clean()
        self.assertFalse(folder.exists())
        self.assertFalse((self.device / Path(base).parent.relative_to("/")).exists())
        self.assertLessEqual(max(sizes), 12000)

    def test_split_move_stopped(self):
        source = self.host / "program"
        for folder in ("bin", "lib", "lib/deep", "empty"):
            (source / folder).mkdir(parents=True)
            if folder != "empty":
                for i in range(20):
                    (source / folder / (str(i) + "猫" * 42)).write_bytes(b"ours")
        for noted in (False, True):
            with self.subTest(noted=noted):
                journal = self.p._journal
                def stop(script, *args):
                    if script == phone.MOVE:
                        row, stage, dest = args
                        self.assertTrue(row.startswith("\t"))
                        if noted:
                            journal(phone.JOURNAL, row)
                        else:
                            # A folder under this name must not make an unfinished list count.
                            (self.root / dest).mkdir()
                            self.p._read()
                            self.assertNotIn(dest, self.p._kept)
                            (self.root / dest).rmdir()
                        raise KeyboardInterrupt
                    return journal(script, *args)
                with patch.object(self.p, "_journal", stop), self.assertRaises(KeyboardInterrupt):
                    self.p.put(source)
                self.p._kept = None
                self.again()
                self.assertEqual({".kept", "lock"}, set(os.listdir(self.root)))

    def test_many_folders(self):
        self.p._kept = {f"{i}-" + "a" * 100: {} for i in range(125)}
        for i, folder in enumerate(self.p._kept):
            (self.root / folder).mkdir()
            os.utime(self.root / folder, (1000 - i, 1000 - i))
        with patch.object(self.p, "_call", wraps=self.p._call) as calls:
            self.assertEqual(list(reversed(self.p._kept)), self.p._oldest())
        self.assertTrue(all(len(c.args[1].encode()) <= 12000 for c in calls.call_args_list))

    def test_long_prompt(self):
        done = self.p.start(["echo", "猫" * 5000], {}, phone.ROOT, 10)
        self.assertEqual(("猫" * 5000 + "\n").encode(), done.out)

    def test_stops_during_staging(self):
        source = self.host / "release"
        (source / "lib/deep").mkdir(parents=True)
        (source / "empty").mkdir()
        for name in ("lib/deep/a", "lib/deep/b", "lib/c", "lib/d"):
            (source / name).touch()
        for point in ("make", "push", "move", "noted"):
            with self.subTest(point=point):
                call = self.p._call
                def stop(*args, **kw):
                    if point == "noted" and "mv " in args[-1]:
                        self.p._script(phone.JOURNAL, shlex.split(args[-1])[-3])
                        raise KeyboardInterrupt
                    if args[0] == point or point == "move" and "mv " in args[-1]:
                        raise KeyboardInterrupt
                    result = call(*args, **kw)
                    if point == "make" and 'mkdir "$3"' in args[-1]:
                        raise KeyboardInterrupt
                    return result
                with patch.object(self.p, "_call", stop), self.assertRaises(KeyboardInterrupt):
                    self.p.put(source)
                self.p._kept = None
                self.again()
                self.assertFalse(list(self.root.glob(".partial-*")))

    def test_late_temp_name(self):
        source = self.host / "release"
        source.mkdir()
        for name in ("a", "b"):
            (source / name).write_bytes(b"ours")
        call = self.p._call
        def stop(*args, **kw):
            if args[0] == "push":
                raise KeyboardInterrupt
            return call(*args, **kw)
        with patch.object(self.p, "_call", stop), self.assertRaises(KeyboardInterrupt):
            self.p.put(source)
        stage, = self.root.glob(".partial-*")
        (stage / "a.new").write_bytes(b"mine")
        self.p._kept = None
        self.again()
        self.clean()
        self.assertTrue((stage / "a.new").is_file())
        self.assertEqual(b"mine", (stage / "a.new").read_bytes())

    def test_mixed_sizes(self):
        source = self.host / "release"
        source.mkdir()
        for name in ("a", "b", "model"):
            (source / name).write_bytes(name.encode())
        (source / "vocab").symlink_to(self.model("blob"))
        stat = Path.stat
        def size(path, *args, **kw):
            info = stat(path, *args, **kw)
            if path == source / "model":
                return os.stat_result((*info[:6], 3_000_000_000, *info[7:]))
            return info
        with patch.object(Path, "stat", size), patch.object(self.p, "_call", wraps=self.p._call) as calls:
            copy = self.device / self.p.put(source).lstrip("/")
        pushes = [c for c in calls.call_args_list if c.args[0] == "push"]
        self.assertEqual([["a", "b"], ["model"], ["blob"]],
                         [[Path(p).name for p in c.args[1:-1]] for c in pushes])
        self.assertEqual(6000, pushes[1].kwargs["timeout"])
        self.assertEqual(phone.program_files(source)[1], phone.program_files(copy)[1])

    def test_group_neighbour(self):
        source = self.host / "release"
        source.mkdir()
        for name in ("a", "b", "c"):
            (source / name).write_bytes(b"ours")
        script = self.p._script
        def beside(command, *args, **kw):
            result = script(command, *args, **kw)
            if command == phone.MAKE:
                folder = self.root / args[0]
                (folder / "b.new").symlink_to("elsewhere")
                (folder / "c").write_bytes(b"mine")
            return result
        with patch.object(self.p, "_script", beside), patch.object(self.p, "_call", wraps=self.p._call) as calls, \
                self.assertRaisesRegex(RuntimeError, "already"):
            self.p.put(source)
        self.assertNotIn("push", [c.args[0] for c in calls.call_args_list])
        self.again()
        self.clean()
        stage, = self.root.glob(".partial-*")
        self.assertEqual({"b.new", "c"}, set(os.listdir(stage)))
        self.assertEqual(b"mine", (stage / "c").read_bytes())
        self.assertFalse(os.access(stage / "c", os.X_OK))
        self.assertEqual("elsewhere", os.readlink(stage / "b.new"))

    def test_part_of_a_folder(self):
        """Of a folder with other things in it only what was counted is sent, under the same name as from a clean folder."""
        clean, mixed = self.host / "clean", self.host / "mixed"
        for source in (clean, mixed):
            (source / "graph").mkdir(parents=True)
            (source / "genai_config.json").write_bytes(b"{}")
            (source / "graph/model.onnx").write_bytes(b"graph")
        (mixed / "other").mkdir()
        (mixed / "other/weights.onnx.data").write_bytes(bytes(5000))
        (mixed / "graph/left.onnx").write_bytes(b"left")
        path = self.p.put(mixed, only=[mixed / "graph/model.onnx", mixed / "genai_config.json"])
        remote = self.device / path.lstrip("/")
        self.assertEqual({"genai_config.json", "graph", "graph/model.onnx"}, {f.relative_to(remote).as_posix() for f in remote.rglob("*")})
        self.assertEqual(path, self.p.put(clean))

    def test_bad_group(self):
        source = self.host / "release"
        source.mkdir()
        for name in ("a", ODD, "z"):
            (source / name).write_bytes(b"ours")
        call = self.p._call
        def damage(*args, **kw):
            result = call(*args, **kw)
            if args[0] == "push" and len(args) > 3:
                (self.device / args[-1].lstrip("/") / ODD).write_bytes(b"oops")
            return result
        with patch.object(self.p, "_call", damage), self.assertRaisesRegex(phone.RowError, "sha256 mismatch"):
            self.p.put(source)
        self.assertFalse((self.root / phone.program_files(source)[2][:16]).exists())

    def test_a_damaged_copy_goes_away(self):
        first = self.model("m-00001-of-00002.gguf", b"a" * 3000)
        self.model("m-00002-of-00002.gguf", b"b" * 5000)
        call = self.p._call
        def damage(*args, **kw):
            result = call(*args, **kw)
            if args[0] == "push" and "00002-of" in args[1]:
                target = self.device / args[-1].lstrip("/")
                (target / "m-00002-of-00002.gguf" if target.is_dir() else target).write_bytes(b"x" * 5000)
            return result
        with patch.object(phone, "LARGE", 1000), patch.object(self.p, "_call", damage), self.assertRaises(phone.RowError):
            self.p.put(first)
        self.assertEqual([], [p.name for p in self.root.iterdir() if p.is_dir() and p.name != "lock"])

    def test_a_refused_group_goes_away(self):
        # One file vanished on the computer, and adb copied the others all the same.
        source = self.host / "release"
        source.mkdir()
        for name in ("a", "b", "c"):
            (source / name).write_bytes(b"ours")
        call = self.p._call
        def gone(*args, **kw):
            if args[0] != "push":
                return call(*args, **kw)
            call("push", *[x for x in args[1:-1] if not x.endswith("b")], args[-1])
            raise phone.Refused("cannot stat b")
        with patch.object(self.p, "_call", gone), self.assertRaises(phone.Refused):
            self.p.put(source)
        self.again()
        self.p.clean(0)
        self.assertEqual([], [p.name for p in self.root.iterdir() if p.is_dir() and p.name != "lock"])

    def refused(self, source, leave):
        """The phone refuses the first push after it left something there. What is still there after the next start?"""
        call = self.p._call
        def push(*args, **kw):
            if args[0] != "push":
                return call(*args, **kw)
            stage, = self.root.glob(".partial-*")
            leave(stage)
            raise phone.Refused("This phone does not take this file.")
        with patch.object(self.p, "_call", push), self.assertRaises(phone.Refused):
            self.p.put(source)
        self.again()
        self.p.clean(0)
        return sorted(f.relative_to(self.root).as_posix().partition("/")[2] for f in self.root.rglob("*")
                      if f.relative_to(self.root).parts[0].startswith(".partial-"))

    def test_a_refused_copy_leaves_nothing(self):
        model = self.model("model.gguf", b"m" * 4000)
        self.assertEqual([], self.refused(model, lambda stage: None))
        self.assertEqual([], self.refused(model, lambda stage: (stage / "model.gguf.new").write_bytes(b"m" * 2000)))
        source = self.host / "release"
        source.mkdir()
        for name in ("a", "b", "c"):
            (source / name).write_bytes(b"ours")
        def half(stage):
            (stage / "a").write_bytes(b"ours")
            (stage / "b.new").write_bytes(b"ou")
        self.assertEqual([], self.refused(source, half))

    def test_a_refused_copy_leaves_a_neighbour(self):
        # The second group was never pushed, so a file under one of its names is somebody else's.
        source = self.host / "release"
        for name in ("bin/a", "bin/b", "lib/c", "lib/d"):
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_bytes(b"ours")
        left = self.refused(source, lambda stage: (stage / "lib/c").write_bytes(b"MINE"))
        self.assertIn("lib/c", left)

    def test_a_damaged_release_leaves_no_folder(self):
        source = self.host / "release"
        (source / "empty").mkdir(parents=True)
        for name in ("a", "b"):
            (source / name).write_bytes(b"ours")
        call = self.p._call
        def damage(*args, **kw):
            result = call(*args, **kw)
            if args[0] == "push":
                stage, = self.root.glob(".partial-*")
                (stage / "b").write_bytes(b"oops")
            return result
        with patch.object(self.p, "_call", damage), self.assertRaises(phone.RowError):
            self.p.put(source)
        self.again()
        self.assertEqual([], list(self.root.glob(".partial-*")))

    def test_a_slow_answer_is_asked_for_again(self):
        run, slow = subprocess.run, []
        def answer(cmd, **kw):
            if "dumpsys battery" in cmd[-1] and not slow:
                slow.append(cmd)
                raise subprocess.TimeoutExpired(cmd, kw["timeout"])
            return run(cmd, **kw)
        with patch.object(subprocess, "run", answer), patch("phone.time.sleep"):
            state, said = self.p.after_launch()
        self.assertEqual(phone.ANSWERED, said)
        self.assertIn("battery", state)

    def test_a_battery_answer_cut_short(self):
        call = self.p._call
        def cut(*args, **kw):
            if "dumpsys battery" in args[-1]:
                return b"Current Battery Service state:\n  USB powered: true\n  level: 84\n  scale: 100\n  temperature: " + end
            return call(*args, **kw)
        for end, found in ((b"-", None), (b"-\n", None), (b"38", None), (b"385\n", 38.5), (b"385\r\n", 38.5)):
            with self.subTest(end=end), patch.object(self.p, "_call", cut):
                state, said = self.p.after_launch()
                self.assertIsNone(said)
                self.assertEqual((84, True), (state["battery"], state["on_power"]))
                self.assertEqual(found, state.get("battery_c"))

    def test_stopped_before_second_push(self):
        home = self.host / "source"
        home.mkdir()
        for name in ("a", "b"):
            (home / name).write_bytes(b"ours")
        call = self.p._call
        def stop(*args, **kw):
            result = call(*args, **kw)
            if args[0] == "push":
                raise KeyboardInterrupt
            return result
        with patch.object(phone, "LARGE", 1), patch.object(self.p, "_call", stop), self.assertRaises(KeyboardInterrupt):
            self.p.put(home)
        folder, = self.root.glob(".partial-*")
        self.assertFalse((folder / "b").exists())
        (folder / "b").write_bytes(b"mine")
        self.again()
        self.assertEqual(b"mine", (folder / "b").read_bytes())

    def test_old_list_before_the_first_push(self):
        stage = self.root / ".partial-1-2-3"
        stage.mkdir()
        (stage / "b").write_bytes(b"mine")
        row = dict(folder=stage.name, files={"a": None, "b": None})
        (self.root / ".kept").write_text(json.dumps(row) + "\n")
        self.again()
        self.clean(20)
        self.clean()
        self.assertEqual(b"mine", (stage / "b").read_bytes())

    def test_stopped_during_copy(self):
        for restart in (False, True):
            with self.subTest(restart=restart):
                replace = os.replace
                def stop(src, dst):
                    if Path(src).name == "model.new":
                        raise KeyboardInterrupt
                    replace(src, dst)
                with patch.object(os, "replace", stop), self.assertRaises(KeyboardInterrupt):
                    self.p.put(self.model("model"))
                stage, = self.root.glob(".partial-" + self.p._owner + "*")
                self.assertEqual(b"weights", (stage / "model.new").read_bytes())
                if restart:
                    self.p._kept = None      # the former owner did no cleanup
                self.again()
                self.assertFalse(stage.exists())

    def test_temp_name_is_taken(self):
        make = self.p._script
        def beside(script, *args, **kw):
            result = make(script, *args, **kw)
            if script == phone.MAKE:
                (self.root / args[0] / "model.new").write_text("mine")
            return result
        with patch.object(self.p, "_script", beside), self.assertRaisesRegex(RuntimeError, "already"):
            self.p.put(self.model("model"))
        self.again()
        self.clean()
        mine, = self.root.glob(".partial-*/model.new")
        self.assertEqual("mine", mine.read_text())

    def test_restart_without_an_upload(self):
        model = self.model("file")
        cached = self.p.put(model)
        stage = self.root / ".partial-1-2-3"
        stage.mkdir()
        (stage / "part").write_bytes(b"ours")
        self.p._note(stage.name, self.p._files(stage.name))
        (stage / "notes").write_bytes(b"mine")
        self.again()
        self.assertEqual(cached, self.p.put(model))
        self.assertEqual(["notes"], os.listdir(stage))

    def test_long_answer(self):
        # The server needs a second health check and time to finish after TERM.
        folder = self.host / "bin"
        for name, body in {
            "server": """trap 'until [ -f drained ]; do /bin/sleep .01; done; touch stopped; exit 0' TERM
touch listening
while :; do /bin/sleep .01; done""",
            "sleep": """case $1 in *.*) exit 1;; esac
if [ -f posted ]; then
    touch drained
    until [ -f stopped ]; do /bin/sleep .01; done
else
    touch waited
fi""",
            "nc": r"""read -r method rest
until [ -f listening ]; do /bin/sleep .01; done
if [ ! -f ready ]; then touch ready; exit 1; fi
printf 'HTTP/1.1 200 OK\r\n\r\n'
if [ "$method" = POST ]; then
    touch posted
    printf '{"cache_n":0,"answer":"'
    cat answer
    printf '"}'
fi""",
        }.items():
            (folder / name).write_text("#!/bin/sh\n" + body + "\n")
            (folder / name).chmod(0o755)
        answer = self.model("answer", b"a" * 140000)
        script = TOOLS.parent / "programs/llama_server_replies.sh"
        # A phone can run printf as a separate program with a 128 KiB limit on one word.
        done = subprocess.run(["sh", "-c", 'printf() { env printf "$@"; }; . "$0"', script, "server",
                               "--prompt-file", self.model("question", b"why")], cwd=self.host, capture_output=True, timeout=120)
        with self.subTest("health"):
            self.assertTrue((self.host / "waited").exists(), "no pause between health checks")
        with self.subTest("shutdown"):
            self.assertEqual(0, done.returncode, done.stderr)
        with self.subTest("answer"):
            lines = done.stdout.splitlines()
            self.assertEqual(2, len(lines), done.stderr)
            self.assertEqual(b"<<< reply 1 >>>", lines[0])
            self.assertEqual(answer.read_bytes().decode(), json.loads(lines[1])["answer"])

    def test_mksh_signal(self):
        with patch.dict(os.environ, MKSH_STATUS="1"):
            done = self.p.start(["sh", "-c", "kill -9 $$"], {}, phone.ROOT, 10)
        self.assertEqual(137, done.exit)

    def test_update(self):
        facts = self.p.facts()
        props = self.p._shell("getprop")
        with patch.object(self.p, "_shell", side_effect=[props.split("[ro.build.fingerprint]")[0].replace("[100]", "[101]"), "8", ""]):
            after = self.p.facts()
        self.assertEqual(facts["unit"], after["unit"])
        self.assertEqual("Android 15 (EXAMPLE.1/101)", after["system"])

    def test_server_restart(self):
        call = subprocess.run
        def restart(cmd, **kw):
            if "devices" in cmd:
                lines = "* daemon not running; starting now at tcp:5037\n* daemon started successfully\nList of devices attached\nEXAMPLE001 device\n"
                return subprocess.CompletedProcess(cmd, 0, lines.encode(), b"")
            return call(cmd, **kw)
        with patch.object(subprocess, "run", restart):
            self.again()
        for message in (b"adb: error: device offline", b"error: device unauthorized", b"error: device 'EXAMPLE001' not found",
                        b"adb: error: failed to read response from server", b"error: no devices/emulators found"):
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", message)):
                with self.assertRaises(phone.CableError):
                    self.p.state()

    def test_advice_never_names_the_phone(self):
        for others, command in ("", "adb shell ls"), ("EXAMPLE002 device\n", "adb -s SERIAL shell ls"):
            call = subprocess.run
            def several(cmd, **kw):
                done = call(cmd, **kw)
                return subprocess.CompletedProcess(cmd, 0, done.stdout + others.encode(), b"") if "devices" in cmd else done
            self.p.release()
            with patch.object(subprocess, "run", several):
                self.p = phone.Phone("EXAMPLE001", adb=ADB)
            self.addCleanup(self.p.release)
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 124, b"", b"")), \
                 self.assertRaises(RuntimeError) as caught:
                self.p.state()
            self.assertIn(command, str(caught.exception))
            self.assertNotIn("EXAMPLE001", str(caught.exception))

    def test_lock_changed(self):
        owner, = (self.root / "lock").iterdir()
        os.utime(owner, (1, 1))
        other = phone.Phone(adb=ADB)
        self.addCleanup(other.release)
        with self.assertRaisesRegex(RuntimeError, "lock"):
            self.p.start(["true"], {}, phone.ROOT, 5)
        with self.assertRaisesRegex(RuntimeError, "lock"):
            self.p.put(self.model("model"))
        self.assertEqual([other._owner], os.listdir(self.root / "lock"))

    def test_minute(self):
        path = self.model("file")
        call, away, elapsed = self.p._call, [], []
        def unplug(*args, **kw):
            if args[0] == "push" and not away:
                call(*args, **kw)
                away.append(True)
            if away and sum(elapsed) < 60:
                raise phone.CableError(phone.LOST)
            return call(*args, **kw)
        with patch.object(self.p, "_call", unplug), patch("phone.time", wraps=time) as clock:
            clock.sleep.side_effect = elapsed.append
            result = self.p.put(path)
        self.assertEqual(b"weights", (self.device / result.lstrip("/")).read_bytes())
        self.assertFalse(list(self.root.glob(".partial-*")))

    def test_stale_lock_advice(self):
        lock = self.root / "lock"
        owner = next(lock.iterdir()).rename(lock / "1-123-456")
        for name in (owner.name, ""):
            with self.subTest(name=name), self.assertRaises(RuntimeError) as raised:
                phone.Phone(adb=ADB)
            message = str(raised.exception)
            self.assertIn("24 hours", message)
            self.assertIn("adb shell rmdir " + phone.ROOT + "/lock" + ("/" + name if name else ""), message)
            if name:
                owner.rmdir()

    def test_foreign_lock(self):
        self.p.release()
        owner = self.root / "lock/notes"
        owner.mkdir(parents=True)
        os.utime(owner, (1, 1))
        with self.assertRaisesRegex(RuntimeError, "lock.*adb shell ls"):
            phone.Phone(adb=ADB)
        self.assertTrue(owner.is_dir())

    def test_without_setsid(self):
        # Without a separate process group a timeout can leave the engine running.
        sh = self.root.parent / "sh"
        script = UTILITY.replace("os.execvp(cmd,", f'os.environ["PATH"] = {str(self.host / "bin")!r}\nos.execv({shutil.which("sh")!r},')
        sh.write_text(script, encoding="utf-8")
        self.addCleanup(sh.write_text, UTILITY, encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "setsid.*adb shell"):
            self.p.start(["true"], {}, phone.ROOT, 15)

    def coarse_stat(self):
        # Some stat formats have no fraction. A second is no proof of ownership.
        stat = self.host / "bin/stat"
        stat.write_text(f'#!/bin/sh\n{shutil.which("stat")} "$@" | sed "s/[.][0-9]\\{{9\\}}//g"\n')
        stat.chmod(0o755)

    def lazy_stat(self):
        # Writing the inode out loses only the fraction in %y. Keep %z intact.
        written = self.host / "written out"
        stat = self.host / "bin/stat"
        real = shutil.which("stat")
        stat.write_text(f"""#!/bin/sh
if [ -f {shlex.quote(str(written))} ] && [ "$2" = '%s %Y %i %Z %y|%z' ]; then
    {real} "$@" | sed 's/[.][0-9]\\{{9\\}}/.000000000/'
else
    exec {real} "$@"
fi
""")
        stat.chmod(0o755)
        return written

    def test_written_out_copy(self):
        written = self.lazy_stat()
        model = self.model("file")
        path = self.p.put(model)
        copy = self.device / path.lstrip("/")
        # Both forms of the old note can outlive the session that wrote it.
        info = copy.stat()
        for fraction in ("000000000", "796478646"):
            change, nanos = divmod(info.st_ctime_ns, 10**9)
            stamp = f"{info.st_mtime_ns // 10**9} {info.st_ino}.{fraction} {change}.{nanos:09}"
            with (self.root / ".kept").open("a") as out:
                print(json.dumps(dict(folder=copy.parent.name, files={"file": [7, stamp]})), file=out)
            self.again()
            with patch.dict(os.environ, STANDIN_ADB="full"):
                self.assertEqual(path, self.p.put(model))
                written.touch()
                self.assertEqual(path, self.p.put(model))
        self.clean()
        self.assertFalse(copy.exists())

    def test_written_out_preparation(self):
        written = self.lazy_stat()
        base, program = self.p.put(self.model("file")), phone.ROOT + "/0123/main"
        file = self.p.apart(base, program)
        folder = self.root / Path(file).parent.name
        self.assertEqual(0, self.p.start(["cp", file, file + ".good"], {}, phone.ROOT, 10).exit)
        written.touch()
        self.again()
        self.assertEqual(file, self.p.apart(base, program))
        self.assertNotIn("file.good", self.p._apart[folder.name])
        self.assertEqual(0, self.p.start(["cmp", file, file + ".good"], {}, phone.ROOT, 10).exit)
        self.clean()
        self.assertFalse(folder.exists())

    def test_written_out_during_failed_launch(self):
        written = self.lazy_stat()
        file = self.p.apart(self.p.put(self.model("file")), phone.ROOT + "/0123/main")
        folder = self.root / Path(file).parent.name
        self.assertEqual(0, self.p.start(["cp", file, file + ".good"], {}, phone.ROOT, 10).exit)
        remove = self.p._remove
        def finish(*args):
            written.touch()
            return remove(*args)
        with patch.object(self.p, "_remove", finish):
            done = self.p.start(["sh", "-c", 'echo half >"$1.half"; exit 3', "prepare", file], {}, phone.ROOT, 10)
        self.assertEqual(3, done.exit)
        self.assertFalse((folder / "file.half").exists())
        self.assertEqual(b"weights", (folder / "file.good").read_bytes())

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_written_out_room(self):
        written = self.lazy_stat()
        copy = self.device / self.p.put(self.model("old")).lstrip("/")
        self.again()
        written.touch()
        with patch.object(self.p, "_free", side_effect=lambda: 0 if copy.exists() else 7):
            self.p._room(7)
        self.assertFalse(copy.exists())

    def test_written_out_group(self):
        written = self.lazy_stat()
        source = self.host / "program"
        for name in ("bin", "lib"):
            (source / name).mkdir(parents=True)
            for file in ("a", "b"):
                (source / name / file).write_bytes(b"ours")
        replace = os.replace
        def stop(src, dst):
            if dst.parent.name == "lib" and dst.name == "b":
                raise KeyboardInterrupt
            replace(src, dst)
        with patch.object(os, "replace", stop), self.assertRaises(KeyboardInterrupt):
            self.p.put(source)
        stage, = self.root.glob(".partial-*")
        self.assertTrue((stage / "lib/b.new").exists())
        # A previous version wrote the fraction into the identity of a finished push.
        journal = self.root / ".kept"
        row = json.loads(journal.read_text().splitlines()[-1])
        first = stage / "bin/a"
        info = first.stat()
        row["files"]["bin/a"] = f"{phone.digest(first)} {info.st_mtime_ns // 10**9} {info.st_ino}.796478646"
        with journal.open("a") as out:
            print(json.dumps(row), file=out)
        written.touch()
        self.p._kept = None
        self.again()
        self.assertFalse(stage.exists())

    def test_written_out_while_it_is_taken_away(self):
        written = self.lazy_stat()
        copy = self.device / self.p.put(self.model("file")).lstrip("/")
        script = self.p._script
        def late(text, *args, **kw):
            if text == phone.FORGET:
                written.touch()     # after the stamps were read
            return script(text, *args, **kw)
        with patch.object(self.p, "_script", late):
            self.p._forget(copy.parent.name)
        self.assertFalse(copy.exists())

    def test_new_file_between_two_removals(self):
        written = self.lazy_stat()
        stage = self.root / ".partial-1-2-3"
        stage.mkdir()
        (stage / "a").write_bytes(b"ours")
        (stage / "b").write_bytes(b"ou")
        size, stamp = self.p._files("./" + stage.name, "a", raw=True)["a"]
        # An earlier version left one stamp and one open name.
        for last in ("b.new", "b"):
            self.p._script(phone.JOURNAL, json.dumps(dict(folder=stage.name, files={"a": [size, stamp], last: None})))
        script = self.p._script
        def late(text, *args, **kw):
            if text != phone.FORGET or written.exists():
                return script(text, *args, **kw)
            written.touch()     # after the stamps were read
            said = script(text, *args, **kw)
            (stage / "b").write_bytes(b"mine")
            return said
        self.p._kept = None
        with patch.object(self.p, "_script", late):
            self.p._read()
            self.p._forget(stage.name)
        self.assertEqual(["b"], [f.name for f in stage.iterdir()])
        self.assertEqual(b"mine", (stage / "b").read_bytes())

    def test_written_out_neighbour(self):
        written = self.lazy_stat()
        source = self.host / "program"
        source.mkdir()
        for name in ("ours", "changed"):
            (source / name).write_bytes(b"ours")
        folder = self.device / self.p.put(source).lstrip("/")
        changed = folder / "changed"
        when = changed.stat().st_mtime_ns
        changed.write_bytes(b"mine")
        os.utime(changed, ns=(when, when))
        written.touch()
        self.again()
        self.clean()
        self.assertEqual(["changed"], os.listdir(folder))
        self.assertEqual(b"mine", changed.read_bytes())

    def test_short_stamp(self):
        self.coarse_stat()
        model = self.model("model")
        path = self.device / self.p.put(model).lstrip("/")
        when = path.stat().st_mtime_ns
        path.write_bytes(b"changed")
        os.utime(path, ns=(when, when))
        other = self.device / self.p.put(model).lstrip("/")
        self.assertNotEqual(path, other)
        self.again()
        self.assertIn("by hand", self.clean())
        self.assertEqual(b"changed", path.read_bytes())
        self.assertEqual(b"weights", other.read_bytes())

    def test_unfinished_without_a_stamp(self):
        self.coarse_stat()
        path, program = self.model("file"), phone.ROOT + "/0123/main"
        file = self.p.apart(self.p.put(path), program)
        script = 'echo half >"$1.prepared"; exit 3'
        self.assertEqual(3, self.p.start(["sh", "-c", script, "prepare", file], {}, phone.ROOT, 15).exit)
        self.again()
        new = self.p.apart(self.p.put(path), program)
        self.assertNotEqual(file, new)
        self.assertTrue((self.device / (file + ".prepared").lstrip("/")).exists())

    def test_full_after_launch(self):
        source, program = self.model("file"), phone.ROOT + "/0123/main"
        file = self.p.apart(self.p.put(source), program)
        half = self.device / (file + ".prepared").lstrip("/")
        note = self.p._note
        def full(*args, **kw):
            if half.exists():
                raise RuntimeError("no room for a note")
            return note(*args, **kw)
        with patch.object(self.p, "_note", full):
            done = self.p.start(["sh", "-c", 'echo half >"$1.prepared"; exit 3', "prepare", file], {}, phone.ROOT, 5)
        self.assertEqual(3, done.exit)
        self.assertFalse(half.exists())

    def test_failed_preparation(self):
        path = self.model("file")
        program = phone.ROOT + "/0123/main"
        file = self.p.apart(self.p.put(path), program)
        script = 'echo half >"$1.prepared"; kill -9 $$'
        done = self.p.start(["sh", "-c", script, "prepare", file], {}, phone.ROOT, 15)
        self.assertNotEqual(0, done.exit)
        self.again()
        new = self.p.apart(self.p.put(path), program)
        self.assertFalse((self.device / (new + ".prepared").lstrip("/")).exists())

    def test_whole_seconds(self):
        # A sleep that refuses a fraction must not turn sampling into a busy loop.
        sleep = self.host / "bin/sleep"
        sleep.write_text('#!/bin/sh\necho "$1" >>count\ncase $1 in *.*) exit 1;; esac\n')
        sleep.chmod(0o755)
        script = 'until [ -s count ] && [ "$(wc -l <count)" -ge 4 ]; do /bin/sleep .01; done'
        done = self.p.start(["sh", "-c", script], {}, phone.ROOT, 10)
        self.assertFalse(done.killed)
        self.assertEqual([.15, 1, .25, 1], list(map(float, (self.root / "count").read_text().splitlines()[:4])))

    def test_a_shell_that_can_wait_starts_no_program_between_two_looks(self):
        """The shell of a phone can. Here it is bash, where that is new enough."""
        bash = shutil.which("bash")
        with subprocess.Popen([bash or "false", "-c", "read -t 0.01 -r _; [ $? -gt 128 ]"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL) as asked:
            if asked.wait(): self.skipTest("no shell here can wait for a part of a second")
        (self.host / "bin/sh").symlink_to(bash)
        sleep = self.host / "bin/sleep"
        sleep.write_text('#!/bin/sh\necho "$1" >>count\nexec /bin/sleep "$1"\n')
        sleep.chmod(0o755)
        done = self.p.start([sys.executable, "-c", LOOKS + "looks(6)"], {}, phone.ROOT, 60)
        self.assertEqual((0, False), (done.exit, done.killed))
        self.assertGreater(len(done.samples), 5)
        self.assertLess(len(done.samples), 3 + (done.ended - done.started) / .2)
        self.assertFalse((self.root / "count").exists())
        # The end of the cable is still seen, and by the one that stops the program.
        done = self.p.start(["/bin/sleep", "60"], {}, phone.ROOT, 1)
        self.assertTrue(done.killed)
        self.assertLess(done.ended - done.started, 30)

    def test_windows_adb_goes_offline_during_upload(self):
        run = subprocess.run
        def offline(cmd, **kw):
            if "shell" in cmd and ".partial-" in cmd[-1] and not clock.sleep.called:
                return subprocess.CompletedProcess(cmd, 1, b"", b"adb.exe: device offline\r\n")
            return run(cmd, **kw)
        with patch.object(subprocess, "run", offline), patch("phone.time", wraps=time) as clock:
            clock.sleep.return_value = None
            path = self.p.put(self.model("file"))
            clock.sleep.assert_called_once()
        self.assertEqual(b"weights", (self.device / path.lstrip("/")).read_bytes())

    def test_push_is_not_a_cable_fault(self):
        run = subprocess.run
        def deny(cmd, **kw):
            if "push" in cmd:
                return subprocess.CompletedProcess(cmd, 1, b"", b"adb: error: failed to copy: Permission denied")
            return run(cmd, **kw)
        with patch.object(subprocess, "run", deny), patch("phone.time", wraps=time) as clock:
            clock.sleep.return_value = None
            with self.assertRaisesRegex(RuntimeError, "push.*adb shell ls"):
                self.p.put(self.model("model"))
            clock.sleep.assert_not_called()

    def test_refusal_with_a_serial(self):
        run = subprocess.run
        def refuse(cmd, **kw):
            if "push" in cmd:
                reason = f"EXAMPLE001 refused {cmd[-2]}\r\n"
                return subprocess.CompletedProcess(cmd, 1, b"", reason.encode())
            return run(cmd, **kw)
        with patch.object(subprocess, "run", refuse), patch("phone.time", wraps=time) as clock:
            clock.sleep.return_value = None
            with self.assertRaisesRegex(RuntimeError, "refused") as failure:
                self.p.put(self.model("model"))
            self.assertNotIn("EXAMPLE001", str(failure.exception))
            self.assertNotIn(str(self.host), str(failure.exception))
            clock.sleep.assert_not_called()

    def test_phone_gone_after_a_push(self):
        run = subprocess.run
        def disconnect(cmd, **kw):
            if "push" in cmd and not clock.sleep.called:
                os.environ["STANDIN_ADB"] = "unplugged"
                return subprocess.CompletedProcess(cmd, 1, b"", b"Transfer failed")
            return run(cmd, **kw)
        with patch.object(subprocess, "run", disconnect), patch("phone.time", wraps=time) as clock:
            clock.sleep.side_effect = lambda _: os.environ.update(STANDIN_ADB="")
            path = self.p.put(self.model("file"))
            clock.sleep.assert_called_once_with(1)
        self.assertEqual(b"weights", (self.device / path.lstrip("/")).read_bytes())

    def test_one_word(self):
        with self.assertRaisesRegex(ValueError, "argument.*prompt_file"):
            self.p.start(["echo", "猫" * 43690 + "ab"], {}, phone.ROOT, 10)

    def test_joined_command(self):
        for args in (["a" * 68000, "b" * 68000], ["'" * 27000]):
            with self.subTest(words=len(args)), self.assertRaisesRegex(ValueError, "argument.*prompt_file"):
                self.p.start(["echo", *args], {}, phone.ROOT, 10)

    def test_large_note(self):
        self.p._read()
        with self.assertRaisesRegex(RuntimeError, "too (many|large)"):
            self.p._note("0123456789abcdef", {str(i): [1, 23] for i in range(9000)})
        self.assertFalse((self.root / ".kept").exists())

    def test_second_push_collides(self):
        src = self.host / "source"
        src.mkdir()
        for name in ("a", "b"):
            (src / name).write_bytes(b"ours")
        call = self.p._call
        def beside(*args, **kw):
            result = call(*args, **kw)
            if args[0] == "push" and args[-1].endswith("/a"):
                (self.device / args[-1].lstrip("/")).with_name("b").write_bytes(b"mine")
            return result
        with patch.object(phone, "LARGE", 1), patch.object(self.p, "_call", beside), self.assertRaisesRegex(RuntimeError, "already.*adb shell ls"):
            self.p.put(src)
        self.again()
        self.assertEqual([b"mine"], [p.read_bytes() for p in self.root.glob(".partial-*/b")])

    def test_facts(self):
        facts = self.p.facts()
        self.assertEqual(self.p.platform, "android-arm64")
        self.assertEqual(facts["unit"], hashlib.sha256(b"EXAMPLE001").hexdigest()[:10])
        self.assertNotIn("EXAMPLE001", str(facts))
        self.assertGreater(facts["cores"], 0)
        self.assertEqual(facts["memory_mb"], 8000)
        self.assertEqual(facts["machine"], "Example Phone")
        self.assertEqual(facts["chip"], "Example Chip")
        self.assertEqual(facts["system"], "Android 15 (EXAMPLE.1/100)")
        self.assertGreater(facts["cable_ms"], 0)
        self.assertEqual(facts["cable_ms"], self.p.facts()["cable_ms"])
        told = self.p._shell
        for nothing in ("", " "):       # a phone that has the property and says nothing in it
            with patch.object(self.p, "_shell", side_effect=lambda *args, **more: told(*args, **more).replace("[Example Chip]", f"[{nothing}]")):
                self.assertIsNone(self.p.facts()["chip"])

    def test_state(self):
        state = self.p.state()
        state.pop("clock_limit", None)      # read from this computer here
        self.assertEqual(state, dict(on_power=True, battery=84, battery_c=31, warm=None, others=False, free_mb=4000))
        for thermal, cpu, args, warm, busy in [(0, 50, "other", "Battery", False),
                                              (2, 50.1, "other", "thermal status is 2", True),
                                              (1, 0, phone.ROOT + "/program", "thermal status is 1", True),
                                              (0, 0, "/data/local/tmp/llmbench/program", "Battery", True)]:
            with patch.object(self.p, "_shell", side_effect=["MemAvailable: 8192 kB",
                              "policy0/scaling_max_freq:900\npolicy0/cpuinfo_max_freq:1000\npolicy4/scaling_max_freq:3000\n"
                              "policy4/cpuinfo_max_freq:3000",
                              b"AC powered: false\nlevel: 4\nscale: 5\ntemperature: 370\n",
                              f"Thermal Status: {thermal}", f"PID %CPU ARGS\n42 {cpu} {args}"]):
                state = self.p.state()
                self.assertEqual(state["thermal"], thermal)
                self.assertIn(warm, state["warm"])
                self.assertEqual((state["others"], "busy_with" in state, state["clock_limit"]), (busy, busy, .9))
                self.assertFalse(state["on_power"])
                self.assertEqual(state["battery"], 80)

    def test_small_load(self):
        """Flag another benchmark at any load and other processes above 50% of one core."""
        for used, others in (("10", False), ("50", False), ("51", True)):
            with patch.object(self.p, "_shell", side_effect=["", "", b"", "", f"42 {used} other"]):
                state = self.p.state()
            self.assertEqual((others, False), (state["others"], "busy" in state))

    def test_resident(self):
        for more in (4, 20, 60):        # a busy computer reads the first word late
            # It ends at once: a look during a slow end would find the memory given back already.
            script = LOOKS + f"print('a', flush=True); held = bytearray(32 << 20); looks({more}); print('b', flush=True); os._exit(0)"
            done = self.p.start([sys.executable, "-c", script], {}, phone.ROOT, 60 + 5 * more)
            numbers = {}
            places.outside(done, numbers, 2, {}, (0, 3))
            if len(done.samples) > 2 and "memory_steady_mb" in numbers: break
        self.assertGreater(len(done.samples), 2)
        self.assertLess(len(done.samples), 3 + (done.ended - done.started) / .2)       # a look each fifth of a second, and one at the end
        self.assertGreater(done.samples[-1][1], 32)
        self.assertGreater(max(size for _, size, *_ in done.samples), 32)
        self.assertGreater(numbers["memory_steady_mb"], 32)
        self.assertIsNone(done.gpu_others)       # a phone says something else of what runs beside

    def test_memory_of_a_short_reply(self):
        """A reply of one second has its steady memory: three looks fall into it. What the program held before and gave back is in its peak alone.
        A computer that is busy just then is asked again."""
        script = "import time; held = bytearray(96 << 20); del held; held = bytearray(32 << 20); print('a', flush=True); time.sleep(1); print('b', flush=True)"
        for _ in range(8):
            done = self.p.start([sys.executable, "-c", script], {}, phone.ROOT, 60)
            numbers = {}
            places.outside(done, numbers, 2, {}, (0, 3))
            if "memory_steady_mb" in numbers: break
        self.assertTrue(32 < numbers["memory_steady_mb"] < 96 < numbers["memory_mb"], numbers)

    def test_a_phone_that_starts_late(self):
        """A launch can take most of a second until the phone begins it. The looks are still held against the reply that they saw: this program is large during its
        reply, and small before and after it."""
        script = ("import time; print('a', flush=True); held = bytearray(96 << 20); time.sleep(1.2); print('b', flush=True); del held; time.sleep(1.2)")
        for wait in ("", "sleep 0.9\n"):
            with self.subTest(wait=wait), patch.object(phone, "RUN", wait + phone.RUN):
                for _ in range(4):
                    done = self.p.start([sys.executable, "-c", script], {}, phone.ROOT, 60)
                    numbers = {}
                    places.outside(done, numbers, 2, {}, (0, 3))
                    if numbers.get("memory_steady_mb", 0) > 96: break       # a computer that is busy just then is asked again
                self.assertGreater(numbers["memory_steady_mb"], 96)
                self.assertTrue(all(done.started < at < done.ended for at, _ in done.samples))

    def test_a_phone_that_hides_its_clock(self):
        """The launch counts all the same. It only has no memory and no clock limit."""
        nothing = self.root / "nothing"
        nothing.touch()
        for clock in ("/proc/none", str(nothing)):
            with self.subTest(clock=clock), patch.object(phone, "RUN", phone.RUN.replace("/proc/uptime", clock)):
                done = self.p.start(["sh", "-c", "echo here; exit 3"], {}, phone.ROOT, 60)
                self.assertEqual((3, b"here\n", b"", None, []), (done.exit, done.out, done.err, done.peak_mb, done.samples))

    def test_no_word_of_the_cleaning_ends_up_in_the_note(self):
        """Somebody cleared the folder of the phone meanwhile, or the note cannot be taken away."""
        for old, new, looks in (('cat "$samples"', 'rm "$samples"; cat "$samples"', False), ('rm -f "$samples"', 'rm -f "$samples" /proc/version', True)):
            with self.subTest(new), patch.object(phone, "RUN", phone.RUN.replace(old, new)):
                self.assertNotEqual(phone.RUN.count(new), 0)
                done = self.p.start(["sh", "-c", "echo here; sleep .5; exit 3"], {}, phone.ROOT, 60)
                self.assertEqual((3, b"here\n", b"", looks), (done.exit, done.out, done.err, bool(done.samples)))

    def test_a_program_that_ends_at_once(self):
        """The program can be over before the reader beside it has opened its file: a phone that is busy, or a program that finds no library."""
        late = phone.RUN.replace('"$samples" 2>/dev/null &', '"$(sleep .4; echo "$samples")" 2>/dev/null &')
        self.assertNotEqual(phone.RUN, late)
        with patch.object(phone, "RUN", late):
            done = self.p.start(["sh", "-c", "echo gone; exit 3"], {}, phone.ROOT, 9)
        self.assertEqual((3, b"gone\n", b"", None, []), (done.exit, done.out, done.err, done.peak_mb, done.samples))
        time.sleep(.6)
        self.assertEqual([], [path.name for path in self.root.iterdir() if path.name.startswith(".peak")])

    def test_the_lowest_clock_limit_during_a_launch(self):
        """The limit can fall while a program runs and be back when it ends, so a look at each end is not enough."""
        clocks = self.host / "cpufreq"
        script = LOOKS + """looks(1)
for now in (1200000, 1400000, 2000000):
    Path(sys.argv[1]).write_text(f"{now}\\n")
    looks(2)        # the first one can have read the clocks before they changed
"""
        # This test waits for the looks, however late they come. That the phone looks soon after the start and then each fifth or quarter of a second is written here.
        for wait in ("pause 0.15 0.15 ", "pause 0.2 0.25 "):
            self.assertEqual(1, phone.RUN.count(wait), wait)
        often = phone.RUN.replace("/sys/devices/system/cpu/cpufreq", str(clocks)).replace("pause 0.2 0.25 ", "pause 0.05 0.05 ")
        def run(files, *before):
            for name, text in files.items():
                (clocks / name).parent.mkdir(parents=True, exist_ok=True)
                (clocks / name).write_text(text, encoding="utf-8")
            with patch.object(phone, "RUN", often):
                return self.p.start([*before, sys.executable, "-c", script, str(self.host / "cpufreq/policy4/scaling_max_freq")] if files else ["true"], {}, phone.ROOT, 60)
        done = run({})
        self.assertEqual((None, None), (done.clock_limit, done.ran_on))      # a phone that does not say it
        some = sorted(os.sched_getaffinity(0))
        files = {"policy0/cpuinfo_max_freq": "1704000\n", "policy0/scaling_max_freq": "1684000\n", "policy0/related_cpus": f"{some[0]}\n",
                 "policy4/cpuinfo_max_freq": "2000000\n", "policy4/scaling_max_freq": "2000000\n", "policy4/related_cpus": f"{some[1]} {some[-1]}\n"}
        done = run(files)
        self.assertEqual((.98, .6), done.clock_limit)
        self.assertGreater(len(done.samples), 2)
        all_cores = ",".join(map(str, sorted({some[0], some[1], some[-1]})))
        self.assertEqual(places.cores_of(all_cores), places.cores_of(done.ran_on[1]))
        self.assertEqual(set(some), places.cores_of(done.ran_on[0]))
        # Only the groups of cores count that the program can use. One that does not say its cores counts always.
        self.assertEqual((.98, .98), run(files, "taskset", "-c", str(some[0])).clock_limit)
        tied = run(files, "taskset", "-c", str(some[-1]))
        self.assertEqual(((1.0, .6), str(some[-1])), (tied.clock_limit, tied.ran_on[0]))
        for now, share in ((950000, .94), (1000000, .99), (1000500, 1.0)):      # Round down so a limit just below 95% or 100% stays below it.
            near = dict(files, **{"policy0/cpuinfo_max_freq": "1000500\n", "policy0/scaling_max_freq": f"{now}\n"})
            self.assertEqual((share, share), run(near, "taskset", "-c", str(some[0])).clock_limit)
        # Cores that the phone takes away while the program runs are missing too.
        late = LOOKS + "looks(1)\nos.sched_setaffinity(0, {int(sys.argv[1])})\nlooks(2)"
        with patch.object(phone, "RUN", often):
            self.assertEqual(str(some[0]), self.p.start([sys.executable, "-c", late, str(some[0])], {}, phone.ROOT, 60).ran_on[0])
        # A group that is switched off during the launch: its file opens and gives nothing.
        (clocks / "policy6/scaling_max_freq").mkdir(parents=True)
        off = {"policy6/cpuinfo_max_freq": "2000000\n", "policy6/related_cpus": f"{some[0]}\n"}
        self.assertEqual((.98, .6), run(dict(files, **off)).clock_limit)
        (clocks / "policy4/related_cpus").unlink()
        done = run({k: v for k, v in files.items() if k != "policy4/related_cpus"}, "taskset", "-c", str(some[0]))
        self.assertEqual(((.98, .6), None), (done.clock_limit, done.ran_on))

    def test_launch(self):
        path = self.host / ODD
        path.mkdir()
        (path / ODD).mkdir()
        (path / ODD / ODD).write_text("ok", encoding="utf-8")
        folder = self.p.put(path) + "/" + ODD
        script = LOOKS + """text = sys.argv[1]
assert text == os.environ["TEST"]
assert Path(text).read_text(encoding="utf-8") == "ok"
sys.stderr.buffer.write(b"error\\xff")
sys.stdout.buffer.write(text.encode())
sys.stdout.flush()
buf = bytearray(32 * 1024 * 1024)
time.sleep(1)
looks(1, os.environ["ROOT"])        # one at its memory
sys.stdout.buffer.write(b"\\xfe")
sys.exit(42)
"""
        done = self.p.start([sys.executable, "-c", script, ODD], {"TEST": ODD, "ROOT": str(self.root)}, folder, 60)
        self.assertEqual(done.exit, 42)
        self.assertEqual(done.out, ODD.encode() + b"\xfe")
        self.assertEqual(done.err, b"error\xff")
        self.assertGreater(done.peak_mb, 32)
        self.assertFalse(done.killed)
        self.assertEqual([len(ODD.encode()), 1], [length for length, _ in done.pieces])
        (_, first), (_, last) = done.pieces
        self.assertLess(done.started, first)
        self.assertGreater(last - first, .35)       # a busy computer reads the first one late
        self.assertLessEqual(last, done.ended)

    def test_missing_folder(self):
        with self.assertRaisesRegex(RuntimeError, "cannot enter the program folder.*adb shell ls"):
            self.p.start(["true"], {}, phone.ROOT + "/missing", 60)

    def test_missing_exit(self):
        # A cable can fail after stdout has already arrived.
        script = """from pathlib import Path
count = Path("count")
count.write_bytes(count.read_bytes() + b"x" if count.exists() else b"x")
print("ok")
"""
        with patch.object(phone, "RUN", phone.RUN.replace("printf", ":")):
            with self.assertRaisesRegex(phone.CableError, "lost the phone.*Reconnect"):
                self.p.start([sys.executable, "-c", script], {}, phone.ROOT, 60)
        self.assertEqual((self.root / "count").read_bytes(), b"x")

    def test_engine(self):
        model = self.host / "model"
        prompt = self.host / ODD
        prompt.write_text(ODD, encoding="utf-8")
        engine = TOOLS / "engine.py"
        subprocess.run([sys.executable, engine, "--make-model", model], check=True)
        cmd = [sys.executable, self.p.put(engine), "-m", self.p.put(model), "-f",
               self.p.put(prompt), "-n", "4", "--threads", "4"]
        done = self.p.start(cmd, {"STANDIN_TROUBLE": "crash"}, phone.ROOT, 60)
        self.assertEqual(done.exit, 139)
        self.assertEqual(done.out, b"Local AI ")
        self.assertIn(b"Example 2B", done.err)

    @unittest.skipUnless(shutil.which("taskset"), "taskset unavailable")
    def test_taskset(self):
        cores = set(range(4, 8)) & os.sched_getaffinity(0)
        if not cores:
            self.skipTest("CPUs 4 to 7 unavailable")
        script = "import os, sys; print(sorted(os.sched_getaffinity(0)), *sys.argv[1:])"
        cmd = ["taskset", "f0", sys.executable, "-c", script, "--threads", "4"]
        done = self.p.start(cmd, {}, phone.ROOT, 60)
        self.assertEqual(done.out, f"{sorted(cores)} --threads 4\n".encode())
        self.assertEqual(done.exit, 0)

    def test_timeout(self):
        script = """import subprocess, sys, time
subprocess.Popen([sys.executable, "-c", '''from pathlib import Path; import time
while not Path('over').exists(): time.sleep(.02)
Path('leak').touch()'''])
print('started', flush=True)
time.sleep(60)
"""
        for limit in (.8, 4, 16):       # a busy computer needs longer to begin
            try:
                done = self.p.start([sys.executable, "-c", script], {}, phone.ROOT, limit)
            except phone.CableError:
                continue
            if done.out: break
        self.assertTrue(done.killed)
        self.assertEqual(done.out, b"started\n")
        (self.root / "over").touch()
        time.sleep(.85)
        self.assertFalse((self.root / "leak").exists())

    def test_adb_on_windows(self):
        """There adb writes everything as text: every \\n comes with a \\r before it, in the output of a program and in what the phone says of its files."""
        windows = self.host / "adb-windows"
        windows.write_text(f"""#!{sys.executable}
import subprocess, sys, threading
p = subprocess.Popen([{str(ADB)!r}, *sys.argv[1:]], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
def copy(source, out):
    while part := source.read1(65536):
        for byte in part.replace(b"\\n", b"\\r\\n"):       # no reader gets the two together
            out.write(bytes([byte])); out.flush()
threads = [threading.Thread(target=copy, args=pair) for pair in ((p.stdout, sys.stdout.buffer), (p.stderr, sys.stderr.buffer))]
[t.start() for t in threads]; [t.join() for t in threads]
sys.exit(p.wait())
""", encoding="utf-8")
        windows.chmod(0o755)
        self.p.release()
        self.p = phone.Phone(adb=windows)
        file = self.host / "model"
        file.write_bytes(b"payload")
        path = self.p.put(file)
        self.p.release()
        self.p = phone.Phone(adb=windows)
        with patch.object(self.p, "_upload", side_effect=AssertionError("it is there already")):
            self.assertEqual(path, self.p.put(file))
        script = "import sys; sys.stdout.buffer.write(b'one\\r\\ntwo\\n'); sys.stderr.buffer.write(b'speed 5\\nend\\n'); sys.exit(3)"
        done = self.p.start([sys.executable, "-c", script], {}, phone.ROOT, 60)
        self.assertEqual((3, b"one\r\ntwo\n", b"speed 5\nend\n"), (done.exit, done.out, done.err))
        self.assertEqual(len(done.out), sum(length for length, _ in done.pieces))

    def test_ctrl_c(self):
        # Only the computer receives Ctrl-C. The grandchild must still die.
        child = """from pathlib import Path
import os, signal, sys, time
os.kill(int(sys.argv[1]), signal.SIGINT)
time.sleep(.8)
Path("leak").touch()
"""
        parent = "import subprocess, sys; subprocess.run([sys.executable, '-c', *sys.argv[1:]])"
        with self.assertRaises(KeyboardInterrupt):
            self.p.start([sys.executable, "-c", parent, child, str(os.getpid())], {}, phone.ROOT, 60)
        time.sleep(.9)
        self.assertFalse((self.root / "leak").exists())

    def test_lock(self):
        with self.assertRaisesRegex(RuntimeError, f"process {os.getpid()} holds the phone since"):
            phone.Phone(adb=ADB)
        lock = self.root / "lock"
        owner = next(lock.iterdir()).rename(lock / "1-123-456")        # the clock of that computer says nothing
        with self.assertRaisesRegex(RuntimeError, "process 123 holds the phone since"):
            phone.Phone(adb=ADB)
        owner = owner.rename(lock / self.p._owner)
        os.utime(owner, (time.time() - 86500,) * 2)
        self.p.start(["true"], {}, phone.ROOT, 5)        # a set that takes longer than a day still has the phone
        with self.assertRaisesRegex(RuntimeError, f"process {os.getpid()} holds the phone since"):
            phone.Phone(adb=ADB)
        os.utime(owner, (time.time() - 86500,) * 2)
        other = phone.Phone("EXAMPLE001", adb=ADB)
        self.p.release()
        self.assertTrue(lock.exists())
        other.release()
        self.assertFalse(lock.exists())

    def test_lock_is_a_link(self):
        self.p.release()
        elsewhere = self.host / "elsewhere"
        (elsewhere / "notes").mkdir(parents=True)
        (self.root / "lock").symlink_to(elsewhere)
        with self.assertRaises(RuntimeError):
            phone.Phone(adb=ADB)
        self.assertTrue((elsewhere / "notes").is_dir())

    def test_left_by_a_killed_run(self):
        """A run that was killed says no goodbye. The next one of the same computer sees that it is gone and does not wait for a day."""
        ended = subprocess.Popen([sys.executable, "-c", ""])
        ended.wait()
        self.assertEqual((True, False), (places.running(os.getpid()), places.running(ended.pid)))
        lock, (now, _, number, here) = self.root / "lock", self.p._owner.split("-")
        self.assertEqual(here, places.own_name())
        with patch.object(places, "LOCKS", self.host / "another computer"):
            self.assertNotEqual(here, places.own_name())       # also when both have the same name in the network
        for pid, computer, taken in ((os.getpid(), here, False), (ended.pid, "0123abcd", False), (ended.pid, here, True)):
            with self.subTest(pid=pid, computer=computer):
                owner, = lock.iterdir()
                owner.rename(lock / f"{now}-{pid}-{number}-{computer}")
                if not taken:
                    with self.assertRaisesRegex(RuntimeError, f"process {pid} holds the phone since"):
                        phone.Phone(adb=ADB)
                    continue
                other = phone.Phone(adb=ADB)
                self.assertEqual([other._owner], [p.name for p in lock.iterdir()])
                other.release()
                self.assertFalse(lock.exists())

    def test_a_note_that_names_no_file_of_ours(self):
        """A line of .kept that leads out of its folder, or is no list of files, was not written by this program."""
        path = self.p.put(self.model("model.bin"))
        folder = Path(path).parent.name
        mine = self.root.parent / "mine"
        mine.write_text("mine")
        stamp = [mine.stat().st_size, int(mine.stat().st_mtime)]
        with (self.root / ".kept").open("a", encoding="utf-8") as notes:
            for files in ({"../../mine": stamp}, {"x/../../../mine": stamp}, {str(mine): stamp}, ["model.bin"], {"": stamp}):
                notes.write("\n" + json.dumps(dict(folder=folder, files=files)) + "\n")
        self.again()
        self.clean()
        self.assertEqual("mine", mine.read_text())
        self.assertFalse((self.root / folder).exists())

    def model(self, name, data=b"weights"):
        file = self.host / name
        file.write_bytes(data)
        return file

    def test_cache(self):
        file = self.host / ODD
        file.write_bytes(b"payload")
        sha = hashlib.sha256(file.read_bytes()).hexdigest()
        path = self.p.put(file, sha)
        self.assertEqual(phone.ROOT, "/data/local/tmp/edge-llm-bench")
        self.assertEqual(path, f"{phone.ROOT}/{sha[:16]}/{ODD}")
        dest = self.root / sha[:16]
        self.assertEqual((dest / ODD).read_bytes(), b"payload")
        os.utime(dest, (1, 1))
        with patch.dict(os.environ, STANDIN_ADB="full"):
            self.assertEqual(self.p.put(file), path)
        self.assertGreater(dest.stat().st_mtime, 1)
        with self.assertRaisesRegex(RuntimeError, "wrong sha256.*sha256sum"):
            self.p.put(file, "0" * 64)

    def test_one_content_under_two_names(self):
        """Each name has a copy of its own, and is found again. Android makes no hard link for a program that adb starts."""
        one, two = self.host / "model.gguf", self.host / "copy.gguf"
        for file in (one, two):
            file.write_bytes(b"payload")
        mark = hashlib.sha256(b"payload").hexdigest()[:16]
        paths = [self.p.put(file) for file in (one, two)]
        self.assertEqual([f"{phone.ROOT}/{mark}/model.gguf", f"{phone.ROOT}/{mark}-2/copy.gguf"], paths)
        with patch.dict(os.environ, STANDIN_ADB="full"):        # nothing is copied again
            self.assertEqual(paths, [self.p.put(file) for file in (one, two)])
            self.again()
            self.assertEqual(paths, [self.p.put(file) for file in (one, two)])
        self.assertEqual(2, self.clean().count(" 7 bytes"))
        self.assertEqual([".kept", "lock"], sorted(f.name for f in self.root.iterdir()))

    def again(self):
        """Another session with the phone."""
        self.p.release()
        self.p = phone.Phone(adb=ADB)

    def clean(self, keep=0):
        with patch("sys.stdout", io.StringIO()) as output:
            self.p.clean(keep)
        return output.getvalue()

    def test_a_file_of_a_cache_keeps_the_name_of_its_link(self):
        """The Hugging Face cache has `snapshots/<commit>/model.litertlm`, a link to `blobs/<digest>`. An engine can read the kind of a file from its name."""
        blob = self.model("0a" * 32)
        link = self.host / "snapshot" / "model.litertlm"
        link.parent.mkdir()
        try:
            link.symlink_to(Path("..") / blob.name)
        except OSError:
            self.skipTest("no links here")
        path = self.p.put(link)
        self.assertEqual(f"{phone.ROOT}/{hashlib.sha256(b'weights').hexdigest()[:16]}/model.litertlm", path)
        self.assertEqual(b"weights", (self.device / path.lstrip("/")).read_bytes())
        with patch.dict(os.environ, STANDIN_ADB="full"):        # nothing is copied again
            self.assertEqual(path, self.p.put(link))
        self.assertEqual("model.litertlm", Path(self.p.apart(path, phone.ROOT + "/0123/main")).name)

    def test_other_content_under_the_name(self):
        """The name of a folder is no proof of what lies in it. Looked at once in a session. What somebody else put there stays, and the
        file goes beside it."""
        file = self.host / "model"
        file.write_bytes(b"payload")
        path = self.device / self.p.put(file).lstrip("/")
        path.unlink()
        path.write_bytes(b"other")
        self.again()
        beside = self.device / self.p.put(file).lstrip("/")
        self.assertEqual((b"other", b"payload"), (path.read_bytes(), beside.read_bytes()))
        self.assertEqual(path.parent.name + "-2", beside.parent.name)
        call = self.p._call
        with patch.object(self.p, "_call", side_effect=call) as calls:
            self.p.put(file)
        self.assertNotIn("sha256sum", str(calls.call_args_list))
        # The same without a word of it in .kept.
        (self.root / ".kept").unlink()
        self.again()
        self.assertEqual(path.parent.name + "-3", Path(self.p.put(file)).parent.name)
        self.assertEqual((b"other", b"payload"), (path.read_bytes(), beside.read_bytes()))

    def test_each_program_writes_beside_its_own_link(self):
        """A program that keeps what it prepared beside the file, under the name of the file alone: another release never reads it."""
        model = self.host / "a model.bin"
        model.write_bytes(b"weights")
        script = ("import sys; from pathlib import Path; file = Path(sys.argv[1]); kept = Path(str(file) + '.prepared'); "      # as the engines name them
                  "print(file.read_bytes().decode(), kept.read_text() if kept.exists() else 'prepares'); kept.write_text('by ' + sys.argv[2])")
        path, folders = self.p.put(model), {}
        for release, words in (("one", "prepares"), ("two", "prepares"), ("one", "by one"), ("two", "by two")):
            file = self.p.apart(path, f"{phone.ROOT}/{release}/bin/program")
            folders[release] = self.root / Path(file).parent.name
            done = self.p.start([sys.executable, "-c", script, file, release], {}, phone.ROOT, 60)
            self.assertEqual((0, "weights " + words), (done.exit, done.out.decode().strip()))
        self.assertEqual({"a model.bin"}, set(os.listdir(self.root / Path(path).parent.name)))
        self.assertEqual([{"a model.bin", "a model.bin.prepared"}] * 2, [set(os.listdir(folder)) for folder in folders.values()])
        (folders["two"] / "notes").write_bytes(b"mine")
        self.again()
        said = self.clean()
        self.assertFalse(folders["one"].exists())
        self.assertEqual(["notes"], os.listdir(folders["two"]))
        self.assertIn(folders["two"].name + " keeps files. Check 1", said)
        self.assertFalse((self.root / Path(path).parent.name).exists())

    def test_what_others_put_beside_a_model(self):
        """A file already there or changed since the last launch remains private even if the program writes to it."""
        model = self.host / "model.bin"
        model.write_bytes(b"weights")
        write = "import sys; from pathlib import Path; p = Path(sys.argv[1]); [p.with_name(n).write_text('own') for n in sys.argv[2:]]"
        start = lambda file, *names: self.p.start([sys.executable, "-c", write, file, *names], {}, phone.ROOT, 60)
        program = phone.ROOT + "/0123/main"
        file = self.p.apart(self.p.put(model), program)
        folder = self.root / Path(file).parent.name
        own, changed = ["model.bin.prepared", "model.bin_cache"], "model.bin.changed"
        start(file, *own, changed)
        (folder / changed).write_text("by somebody else")
        (folder / "notes").write_text("mine")
        self.again()
        self.assertEqual(file, self.p.apart(self.p.put(model), program))
        start(file, own[0], "model.bin.second", changed, "notes", "report")
        self.again()
        self.clean()
        self.assertEqual({changed, "notes", "report"}, set(os.listdir(folder)))

    def test_notes_during_a_launch(self):
        for lost in (False, True):
            with self.subTest(lost=lost):
                file = self.p.apart(self.p.put(self.model("weights.bin")), phone.ROOT + "/0123/main")
                folder = self.root / Path(file).parent.name
                command = ["touch", file + ".notes", file + "_123_7.xnnpack_cache"]
                with patch.object(self.p, "_written", side_effect=phone.CableError if lost else self.p._written):
                    self.assertEqual(0, self.p.start(command, {}, phone.ROOT, 10).exit)
                self.again()
                self.clean()
                self.assertEqual(["weights.bin.notes"], os.listdir(folder))

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_no_launch_report(self):
        program = phone.ROOT + "/0123/main"
        model = self.model("file")
        for cleanup in ("clean", "room"):
            with self.subTest(cleanup=cleanup):
                file = self.p.apart(self.p.put(model), program)
                folder = self.root / Path(file).parent.name
                half = folder / "file.prepared"
                wait = subprocess.Popen.wait
                def hung(proc, timeout=None):
                    if timeout == 9:
                        wait(proc, 15)     # the copy finished, but adb did not report it
                    if timeout in (9, 30):
                        raise subprocess.TimeoutExpired(proc.args, timeout)
                    return wait(proc, timeout)
                with self.assertRaises(phone.CableError):
                    if cleanup == "room":
                        with patch.object(subprocess.Popen, "wait", hung), \
                             patch.object(subprocess.Popen, "kill", lambda proc: setattr(proc, "returncode", -9)):
                            self.p.start(["cp", file, file + ".prepared"], {}, phone.ROOT, 9)
                    else:
                        with patch.object(phone, "RUN", phone.RUN.replace("printf", ":")):
                            self.p.start(["cp", file, file + ".prepared"], {}, phone.ROOT, 5)
                self.again()
                fresh = self.p.apart(self.p.put(model), program)
                self.assertNotEqual(file, fresh)
                self.assertFalse((self.device / (fresh + ".prepared").lstrip("/")).exists())
                if cleanup == "room":
                    with patch.object(self.p, "_free", side_effect=lambda: 0 if half.exists() else 7):
                        self.p._room(7)
                else:
                    self.clean()
                    self.again()
                self.assertFalse(folder.exists())

    def test_start_is_durable_before_popen(self):
        program = phone.ROOT + "/0123/main"
        model = self.model("file")
        file = self.p.apart(self.p.put(model), program)
        folder = self.root / Path(file).parent.name
        self.p.start(["cp", file, file + ".good"], {}, phone.ROOT, 5)
        journal = self.root / ".kept"
        before = journal.read_bytes()
        popen = subprocess.Popen
        def stop(cmd, **kw):
            if "setsid" not in cmd[-1]:
                return popen(cmd, **kw)
            self.assertNotEqual(before, journal.read_bytes())
            raise KeyboardInterrupt
        with patch.object(subprocess, "Popen", stop), patch.object(self.p, "_written", side_effect=phone.CableError), \
             self.assertRaises(KeyboardInterrupt):
            self.p.start(["true", file], {}, phone.ROOT, 5)
        self.again()
        self.assertNotEqual(file, self.p.apart(self.p.put(model), program))
        self.clean()
        self.assertFalse(folder.exists())

    def test_a_launch_that_was_interrupted(self):
        """What the program had written by then can be taken away too."""
        model = self.model("model.bin")
        file = self.p.apart(self.p.put(model), phone.ROOT + "/0123/main")
        folder = self.root / Path(file).parent.name
        write = "import sys, time; from pathlib import Path; Path(sys.argv[1] + '.prepared').write_text('own'); time.sleep(20)"
        wait = subprocess.Popen.wait
        def interrupt(process, timeout=None):
            if timeout == 9:
                while not (folder / "model.bin.prepared").exists():
                    time.sleep(.02)
                raise KeyboardInterrupt
            return wait(process, timeout)
        with patch.object(subprocess.Popen, "wait", interrupt), self.assertRaises(KeyboardInterrupt):
            self.p.start([sys.executable, "-c", write, file], {}, phone.ROOT, 9)
        self.again()
        self.clean()
        self.assertFalse(folder.exists())

    def test_a_link_that_leads_elsewhere(self):
        """Nothing is written through a link that somebody put in the place of this program's own folder or link."""
        model = self.host / "model.bin"
        model.write_bytes(b"weights")
        program, elsewhere = phone.ROOT + "/0123/main", self.host / "private"
        folder = self.root / Path(self.p.apart(self.p.put(model), program)).parent.name
        elsewhere.mkdir()
        for place in (folder / "model.bin", folder):
            with self.subTest(place.name):
                place.unlink() if place.is_symlink() else place.rename(self.host / "old")
                place.symlink_to(elsewhere)
                with self.assertRaisesRegex(ValueError, "0123.*is not what this program put there"):
                    self.p.apart(self.p.put(model), program)
                self.assertEqual([], os.listdir(elsewhere))

    def test_a_prepared_file_that_became_a_link(self):
        """The next start would write through it into a file of somebody else."""
        model = self.model("model.bin")
        program, write = phone.ROOT + "/0123/main", "import sys; from pathlib import Path; Path(sys.argv[1]).with_name('prepared').write_text('own')"
        file = self.p.apart(self.p.put(model), program)
        self.p.start([sys.executable, "-c", write, file], {}, phone.ROOT, 60)
        prepared, personal = self.root / Path(file).parent.name / "prepared", self.host / "personal"
        personal.write_text("mine")
        prepared.unlink()
        prepared.symlink_to(personal)
        with self.assertRaisesRegex(ValueError, "is not what this program put there"):
            self.p.apart(self.p.put(model), program)
        self.assertEqual("mine", personal.read_text())

    def test_a_file_that_was_changed_since(self):
        """Also in the same session, and also where size and second are the same: it is not handed over, and it stays."""
        model = self.model("model.bin")
        path = self.device / self.p.put(model).lstrip("/")
        when = path.stat().st_mtime_ns
        path.write_bytes(b"changed")
        os.utime(path, ns=(when, when // 10 ** 9 * 10 ** 9 + (when + 1000) % 10 ** 9))
        other = self.device / self.p.put(model).lstrip("/")
        self.assertNotEqual(path, other)
        self.assertEqual((b"changed", b"weights"), (path.read_bytes(), other.read_bytes()))
        self.again()
        self.clean()
        self.assertEqual((True, False), (path.exists(), other.exists()))

    def test_a_folder_of_that_name_is_there(self):
        """Somebody else's folder and somebody else's link are left as they are."""
        model = self.host / "model.bin"
        model.write_bytes(b"weights")
        path = self.p.put(model)
        name = "0123." + Path(path).parent.name
        (self.root / name).mkdir()
        (self.root / name / "model.bin").symlink_to("elsewhere")
        self.again()
        self.p.put(model)
        file = self.device / self.p.apart(path, phone.ROOT + "/0123").lstrip("/")
        self.assertEqual((name + "-2", b"weights"), (file.parent.name, file.read_bytes()))
        file.unlink()
        file.symlink_to("elsewhere")            # another link under our name since
        self.again()
        self.clean()
        self.assertEqual(["elsewhere"] * 2, [os.readlink(self.root / folder / "model.bin") for folder in (name, name + "-2")])

    def test_leaves_what_others_put_there(self):
        """Neither a name alike nor the name of a folder nor an old note says whose a file is."""
        strangers = (".partial", ".partial-1-2-3", "0123456789abcdef", "someone-else")
        for name in strangers:
            (self.root / name).mkdir()
            (self.root / name / "notes").write_bytes(b"mine")
        model = self.host / "model.bin"
        model.write_bytes(b"weights")
        folder = self.root / Path(self.p.put(model)).parent.name
        mine = {"model.bin.xnnpack_cache", "model.bin_backup", "model.bin.notes", "my notes"}
        for name in mine:
            (folder / name).write_bytes(b"mine")
        (folder / "empty").mkdir()
        self.assertIn(folder.name + " keeps files. Check 4", self.clean())
        self.assertEqual(mine | {"empty"}, set(os.listdir(folder)))
        (folder / "model.bin").write_bytes(b"weights")          # a file of somebody else under the old name
        self.again()
        self.clean()
        self.assertTrue((folder / "model.bin").exists())
        self.assertTrue(all((self.root / name / "notes").exists() for name in strangers))

    def test_leaves_a_replacement_and_what_stands_behind_a_link(self):
        home = self.host / "program"
        (home / "sub/deep").mkdir(parents=True)
        for name in ("run", "sub/report", "sub/deep/one"):
            (home / name).write_bytes(b"ours")
        folder = self.root / Path(self.p.put(home)).name
        (folder / "run").write_bytes(b"mine")
        os.utime(folder / "run", (10, 10))
        personal = self.device / "personal"
        (folder / "sub").rename(personal)
        (folder / "sub").symlink_to(personal, target_is_directory=True)
        self.assertNotEqual(folder.name, Path(self.p.put(home)).name)       # another copy, and the note of this one stays
        self.again()
        self.clean()
        self.assertEqual({"run", "sub"}, set(os.listdir(folder)))
        self.assertEqual((b"ours", b"ours"), ((personal / "report").read_bytes(), (personal / "deep/one").read_bytes()))

    def test_every_name_is_written_down_first(self):
        file, call, seen = self.host / "model", self.p._call, []
        file.write_bytes(b"payload")

        def look(*args, **kw):
            kept = self.root / ".kept"
            rows = [json.loads(line) for line in kept.read_text().splitlines() if line] if kept.exists() else []
            words = " ".join(args)
            if args[0] == "push":
                seen.append(("push", rows[-1]["folder"] in words, list(rows[-1]["files"])))
            elif "mv " in words:
                seen.append(("mv", rows[-1]["folder"] in words, list(rows[-1]["files"])))
            return call(*args, **kw)

        with patch.object(self.p, "_call", look):
            self.p.put(file)
        self.assertEqual([("push", True, ["model"]), ("mv", True, ["model"])], seen)

    def test_what_a_dead_session_left(self):
        """A copy that broke off goes with the next cleaning, and only what stands in .kept of it."""
        file = self.host / "model"
        file.write_bytes(b"payload")
        call = self.p._call

        def cut_off(*args, **kw):
            if args[0] == "push":
                call(*args, **kw)
                raise KeyboardInterrupt
            return call(*args, **kw)

        with patch.object(self.p, "_call", cut_off), self.assertRaises(KeyboardInterrupt):
            self.p.put(file)
        lock = self.root / "lock"
        os.utime(next(lock.iterdir()).rename(lock / "1-123-456"), (1, 1))       # that session never said goodbye
        self.p._kept = None
        self.p = phone.Phone(adb=ADB)
        left, = self.root.glob(".partial-*")
        self.assertEqual(["model"], os.listdir(left))
        self.clean()
        self.assertFalse(left.exists())

    def test_reply_lost_after_the_move(self):
        file = self.host / "model"
        file.write_bytes(b"payload")
        call, lost = self.p._call, []

        def lose(*args, **kw):
            result = call(*args, **kw)
            if "mv " in " ".join(args) and not lost:
                lost.append(args)
                raise phone.CableError(phone.LOST)
            return result

        with patch.object(self.p, "_call", lose), patch("phone.time", wraps=time) as clock:
            clock.sleep.return_value = None
            path = self.device / self.p.put(file).lstrip("/")
        self.assertEqual((b"payload", 16), (path.read_bytes(), len(path.parent.name)))
        self.assertEqual({".kept", "lock", path.parent.name}, set(os.listdir(self.root)))

    def test_note_is_a_link(self):
        journal, file = self.device / "journal", self.host / "model"
        journal.write_bytes(b"mine")
        file.write_bytes(b"payload")
        (self.root / ".kept").symlink_to(journal)
        with self.assertRaisesRegex(RuntimeError, "kept is a link"):
            self.p.put(file)
        self.assertEqual(b"mine", journal.read_bytes())

    def test_clean(self):
        files = [self.host / name for name in ("old", "fresh")]
        for file in files:
            file.write_bytes(file.name.encode() * 4096)
        old, fresh = (self.root / Path(self.p.put(file)).parent.name for file in files)
        keep, outside = self.root / "user", self.root.parent / ("e" * 16)
        for folder in (outside, keep):
            folder.mkdir()
            (folder / "item").write_bytes(bytes(16384))
        with (self.root / ".kept").open("a") as note:
            note.write('\ntorn {"folder"\n' + json.dumps({"folder": "../" + outside.name, "files": {"item": None}}) + "\n")
        os.utime(old, (10, 10))
        listing = self.clean(25000 / phone.GB)
        self.assertIn(f"{keep.name} has no note, so it stays.", listing)
        self.assertIn(f"{old.name} 12288 bytes", listing)
        self.assertNotIn(fresh.name, listing)
        self.assertFalse(old.exists())
        self.assertTrue(all(p.exists() for p in (fresh, keep, outside / "item")))
        self.p.release()
        env = dict(os.environ, PATH=str(TOOLS) + os.pathsep + os.environ["PATH"])
        clean = [sys.executable, "-B", phone.__file__, "clean", "--keep-gb", "0", "--on"]
        other = subprocess.run([*clean, "EXAMPLE002"], env=env, encoding="utf-8", capture_output=True)
        self.assertEqual((1, True), (other.returncode, "no matching phone" in other.stderr))
        listing = subprocess.check_output([*clean, "EXAMPLE001"], env=env, encoding="utf-8")
        self.assertIn(fresh.name, listing)
        self.assertFalse(fresh.exists())
        self.assertTrue(keep.exists() and (outside / "item").exists())

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_room_before_preparation(self):
        one = self.model("large-00001-of-00002.gguf", b"one")
        self.model("large-00002-of-00002.gguf", b"two")
        base = self.p.put(one)
        program = phone.ROOT + "/0123/main"
        note = self.root / ".kept"
        before = note.read_bytes()
        with patch.object(self.p, "_free", return_value=2 * phone.GB + 5), self.assertRaisesRegex(ValueError, "2147483654"):
            self.p.apart(base, program)
        self.assertEqual(before, note.read_bytes())
        with patch.object(self.p, "_free", return_value=2 * phone.GB + 6):
            prepared = self.p.apart(base, program)
        self.assertEqual(0, self.p.start(["cp", prepared, prepared + ".cache"], {}, phone.ROOT, 15).exit)
        with patch.object(self.p, "_free", side_effect=AssertionError):
            self.assertEqual(prepared, self.p.apart(base, program))

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_room_after_failed_preparation(self):
        model = self.model("file")
        program = phone.ROOT + "/0123/main"
        path = self.p.apart(self.p.put(model), program)
        done = self.p.start(["sh", "-c", 'echo half >"$1.half"; exit 3', "prepare", path], {}, phone.ROOT, 15)
        self.assertEqual(3, done.exit)
        self.again()
        base = self.p.put(model)
        with patch.object(self.p, "_free", return_value=2 * phone.GB), self.assertRaises(phone.NoRoom):
            self.p.apart(base, program)
        self.assertEqual(path, self.p.apart(base, program))

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_preparations_before_models(self):
        old = self.device / self.p.put(self.model("old", b"saved")).lstrip("/")
        base = self.p.put(self.model("base"))
        copies = []
        for tag in ("1111", "2222", "3333"):
            path = self.p.apart(base, f"{phone.ROOT}/{tag}/main")
            self.assertEqual(0, self.p.start(["cp", path, path + ".cache"], {}, phone.ROOT, 15).exit)
            copies.append(self.device / (path + ".cache").lstrip("/"))
        self.p._spoilt.add(copies[-1].parent.name)
        self.p._note(copies[-1].parent.name, self.p._kept[copies[-1].parent.name])
        for n, file in enumerate([old, *copies], 1):
            os.utime(file.parent, (n, n))
        self.again()
        self.p._read()
        self.p.later = {Path(base).parent.name}
        with patch.object(self.p, "_free", side_effect=[0, 7, 0, 7]):
            self.p._room(7)
            self.assertFalse(copies[-1].exists())
            self.p._room(7)
        self.assertFalse(copies[0].exists())
        self.assertTrue(copies[1].exists() and old.exists())

    def test_clean_abandoned_first(self):
        base = self.p.put(self.model("file"))
        old = self.device / base.lstrip("/")
        os.utime(old.parent, (1, 1))
        for keep in (20, 7 / phone.GB):
            path = self.p.apart(base, phone.ROOT + "/0123/main")
            folder = self.root / Path(path).parent.name
            with patch.object(phone, "RUN", phone.RUN.replace("printf", ":")), self.assertRaises(phone.CableError):
                self.p.start(["cp", path, path + ".half"], {}, phone.ROOT, 15)
            self.again()
            self.clean(keep)
            self.assertFalse(folder.exists())
            self.assertTrue(old.exists())

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_cable_lost_while_writing(self):
        for cleanup in ("clean", "room", "later"):
            with self.subTest(cleanup=cleanup):
                base = self.p.put(self.model("file"))
                path = self.p.apart(base, phone.ROOT + "/0123/main")
                folder = self.root / Path(path).parent.name
                personal = folder / "file.notes"
                personal.write_text("mine")
                with patch.object(phone, "RUN", phone.RUN.replace("printf", ":")), \
                     patch.object(self.p, "_written", side_effect=phone.CableError), self.assertRaises(phone.CableError):
                    self.p.start(["cp", path, path + ".half"], {}, phone.ROOT, 15)
                half = folder / "file.half"
                self.assertEqual(b"weights", half.read_bytes())
                (folder / "other").write_text("private")
                (folder / "file.link").symlink_to(personal)
                self.again()
                if cleanup == "room":
                    self.p.put(self.host / "file")
                    with patch.object(self.p, "_free", side_effect=lambda: 0 if half.exists() else 7):
                        self.p._room(7)
                else:
                    if cleanup == "later":
                        self.p._read()
                        with patch.object(self.p, "_free", return_value=0), self.assertRaises(ValueError):
                            self.p._room(100)
                        (folder / "file.later").write_text("mine")
                        self.again()
                    self.assertIn(folder.name + " keeps files", self.clean())
                expected = ["file.link", "file.notes", "other"]
                if cleanup == "later":
                    expected.insert(0, "file.later")
                self.assertEqual(expected, sorted(os.listdir(folder)))
                self.assertEqual("mine", personal.read_text())
                self.again()

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_late_neighbour_after_a_lost_note(self):
        for age in ("late", "unknown"):
            with self.subTest(age=age):
                path = self.p.apart(self.p.put(self.model(age)), phone.ROOT + "/0123/main")
                folder = self.root / Path(path).parent.name
                journal = self.root / ".kept"
                with patch.object(self.p, "_written", side_effect=phone.CableError), patch("phone.time.time", return_value=1):
                    self.assertEqual(0, self.p.start(["true", path], {}, phone.ROOT, 15).exit)
                row = json.loads(journal.read_text().splitlines()[-1])
                mine = folder / (age + ".notes")
                mine.write_text("mine")
                os.utime(mine, (1, 1))
                if age == "late":
                    self.assertLessEqual(row.get("until", 0), mine.stat().st_ctime + 75)
                    self.assertGreaterEqual(row.get("until", 0), int((folder / age).lstat().st_ctime) + 75)
                    row["until"] = int(mine.stat().st_ctime) - 1
                else:
                    row.pop("until", None)
                with journal.open("a") as out:
                    print(json.dumps(row), file=out)
                self.again()
                with patch("sys.stderr", io.StringIO()) as err:
                    if age == "late":
                        self.p.put(self.host / age)
                        with patch.object(self.p, "_free", return_value=0), self.assertRaises(phone.NoRoom):
                            self.p._room(1)
                        self.assertNotIn(mine.name, self.p._kept.get(folder.name, {}))
                    else:
                        self.clean()
                self.assertTrue(mine.exists())
                self.assertIn(mine.name, err.getvalue())
                self.again()
                self.clean()
                self.assertEqual("mine", mine.read_text())

    def test_old_start_does_not_claim_a_neighbour(self):
        path = self.p.apart(self.p.put(self.model("file")), phone.ROOT + "/0123/main")
        folder = self.root / Path(path).parent.name
        mine = folder / "file.notes"
        mine.write_text("mine")
        with (self.root / ".kept").open("a") as out:
            print(json.dumps(dict(folder=folder.name, files={}, started=self.p._kept[folder.name])), file=out)
        self.again()
        with patch("sys.stderr", io.StringIO()) as err:
            self.assertIn(folder.name + " keeps files", self.clean())
        self.assertRegex(err.getvalue(), r"out of use.*file")
        self.assertEqual("mine", mine.read_text())

    def test_slow_push(self):
        file = self.model("large")
        stat = Path.stat
        def size(path, *args, **kw):
            info = stat(path, *args, **kw)
            if path != file:
                return info
            return os.stat_result((*info[:6], 3_000_000_000, *info[7:]))
        with patch.object(Path, "stat", size), patch.object(self.p, "_call", wraps=self.p._call) as calls:
            path = self.p.put(file)
        push, = [c for c in calls.call_args_list if c.args[0] == "push"]
        self.assertEqual(6000, push.kwargs["timeout"])
        self.assertEqual(file.read_bytes(), (self.device / path.lstrip("/")).read_bytes())

    def test_launch_finished_before_note_failed(self):
        model = self.model("file")
        program = phone.ROOT + "/0123/main"
        path = self.p.apart(self.p.put(model), program)
        note = self.p._note
        def write(*args, **kw):
            if kw.get("ready"):
                raise RuntimeError("no room for a note")
            return note(*args, **kw)
        with patch.object(self.p, "_note", write), patch("sys.stderr", io.StringIO()) as err:
            done = self.p.start(["cat", path], {}, phone.ROOT, 15)
        self.assertEqual((0, b"weights"), (done.exit, done.out))
        self.assertIn("no room for a note", err.getvalue())
        self.again()
        self.assertNotEqual(path, self.p.apart(self.p.put(model), program))

    def test_time_limit_with_slow_adb(self):
        wait = subprocess.Popen.wait
        for hung in (False, True):
            def slow(proc, timeout=None):
                if timeout == 9:
                    wait(proc, 30)
                    raise subprocess.TimeoutExpired(proc.args, timeout)
                if timeout == 3 or hung and timeout == 30:
                    raise subprocess.TimeoutExpired(proc.args, timeout)
                return wait(proc, timeout)
            with self.subTest(hung=hung), patch.object(subprocess.Popen, "wait", slow), \
                 patch.object(subprocess.Popen, "kill", lambda p: setattr(p, "returncode", -9)):
                if hung:
                    with self.assertRaisesRegex(RuntimeError, "time limit"):
                        self.p.start(["true"], {}, phone.ROOT, 9)
                else:
                    self.assertTrue(self.p.start(["true"], {}, phone.ROOT, 9).killed)

    def test_script_path_is_not_an_adb_error(self):
        (self.root / "closed").mkdir()
        with self.assertRaisesRegex(RuntimeError, r"mkdir: .*closed"):
            self.p._script(phone.MAKE, "closed")

    def test_script_error(self):
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", b"first\nmkdir: denied\n")):
            with self.assertRaisesRegex(RuntimeError, "mkdir: denied$") as caught:
                self.p._script(phone.MAKE, "new")
        self.assertNotIn("USB", str(caught.exception))
        self.assertNotIn("first", str(caught.exception))

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_not_enough_even_with_the_cache(self):
        copies = [self.device / self.p.put(self.model(n, n.encode() * 10)).lstrip("/")
                  for n in ("good", "changed", "missing", "old")]
        good, changed, missing, old = copies
        changed.write_bytes(bytes(70))
        missing.unlink()
        self.p._note(old.parent.name, {"old": [30, int(old.stat().st_mtime)]})
        self.again()
        held = self.p.put(self.model("held", bytes(100)))
        with patch.object(self.p, "_free", return_value=2 * phone.GB), self.assertRaisesRegex(ValueError, "need"):
            self.p.put(self.model("new", bytes(41)))
        self.assertEqual(good.read_bytes(), b"good" * 10)
        self.assertTrue(all(p.exists() for p in (changed, old, self.device / held.lstrip("/"))))

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_dead_upload_first(self):
        copy = self.device / self.p.put(self.model("old")).lstrip("/")
        os.utime(copy.parent, (1, 1))
        stage = self.root / ".partial-old"
        stage.mkdir()
        (stage / "one").write_bytes(b"one")
        self.p._note(stage.name, {**self.p._files(stage.name), "two": None})
        (stage / "two").write_bytes(b"two")
        self.again()
        with patch.object(self.p, "_free", return_value=0), self.assertRaises(ValueError):
            self.p.put(self.model("large", bytes(50)))
        self.assertEqual({"one", "two"}, set(os.listdir(stage)))
        self.assertTrue(copy.exists())
        with patch.object(self.p, "_free", side_effect=lambda: 2 * phone.GB + (0 if copy.exists() and stage.exists() else 6)):
            self.p.put(self.model("next", bytes(6)))
        self.assertTrue(copy.exists())
        self.assertFalse(stage.exists())

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_needed_later(self):
        later = self.device / self.p.put(self.model("later", b"future")).lstrip("/")
        old = self.device / self.p.put(self.model("old")).lstrip("/")
        os.utime(later.parent, (1, 1))
        self.again()
        self.p._read()
        self.p.later = {later.parent.name}
        with patch.object(self.p, "_free", side_effect=lambda: 0 if old.exists() and later.exists() else 6):
            self.p._room(6)
        self.assertTrue(later.exists())
        self.assertFalse(old.exists())
        with patch.object(self.p, "_free", side_effect=lambda: 0 if later.exists() else 6):
            self.p._room(6)
        self.assertFalse(later.exists())

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_pressure(self):
        def put(name):
            return self.device / self.p.put(self.model(name, name.encode())).lstrip("/")
        changed, old, newer = map(put, ("changed", "old", "newer"))
        changed.write_bytes(b"mine")
        for i, path in enumerate([changed, old, newer]):
            os.utime(path.parent, (10 + i,) * 2)
        self.again()
        current = put("current")
        os.utime(current.parent, (1, 1))
        beside = self.device / self.p.apart(self.p.put(self.host / "current"), phone.ROOT + "/0123/main").lstrip("/")
        os.utime(beside.parent, (2, 2))
        shell = self.p._shell

        def disk(cmd, *args, **kw):
            if cmd == "df":
                return f"data 9000000 6000000 {2097152 if old.exists() else 3000000} 66% /data"
            return shell(cmd, *args, **kw)
        with patch.object(self.p, "_shell", disk), redirect_stdout(io.StringIO()) as out:
            self.assertTrue(put("next").exists())
        self.assertIn(old.parent.name, out.getvalue())
        self.assertFalse(old.exists())
        self.assertEqual(b"mine", changed.read_bytes())
        self.assertTrue(all(p.exists() for p in (newer, current, beside)))

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_run_too_large(self):
        self.p.put(self.model("held"))
        with patch.object(self.p, "_free", return_value=1), self.assertRaises(ValueError) as error:
            self.p.put(self.model("next", bytes(50)))
        message = str(error.exception)
        self.assertIn("7 bytes", message)
        self.assertRegex(message, r"--model.*--file")
        self.assertIn("adb shell df -k /data", message)
        self.assertNotIn("phone.py clean", message)

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_room_after_a_launch(self):
        base = self.p.put(self.model("file"))
        path = self.p.apart(base, phone.ROOT + "/0123/main")
        self.assertEqual(0, self.p.start(["cp", path, path + ".cache"], {}, phone.ROOT, 15).exit)
        with patch.object(self.p, "_free", side_effect=[2 * phone.GB, 2 * phone.GB + 7, 2 * phone.GB + 14]):
            self.p.put(self.model("next", bytes(14)))
        self.assertFalse((self.device / base.lstrip("/")).exists())
        self.assertFalse((self.device / (path + ".cache").lstrip("/")).exists())

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_whole_upload(self):
        # Each file fits by itself. A full upload would cut into the space the phone needs.
        home = self.host / "program"
        home.mkdir()
        for name in ("one", "two"):
            (home / name).write_bytes(bytes(700))
        shell = self.p._shell

        def disk(cmd, *args, **kw):
            return "data 8000000 5902847 2097153 74% /data" if cmd == "df" else shell(cmd, *args, **kw)
        with patch.object(self.p, "_shell", disk), self.assertRaisesRegex(ValueError, "need 2147485048.*--file"):
            self.p.put(home)
        self.assertEqual(["lock"], os.listdir(self.root))

    def test_bad_df(self):
        shell = self.p._shell
        def disk(cmd, *args, **kw):
            return "data 8000000 1 7999999 ??? /data" if cmd == "df" else shell(cmd, *args, **kw)
        with patch.object(self.p, "_shell", disk), self.assertRaisesRegex(RuntimeError, "adb shell df"):
            self.p.put(self.model("file"))

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_storage(self):
        path = self.host / "input"
        path.write_bytes(b"text")
        shell = self.p._shell

        def low(cmd, *args, **kw):
            return "data 8 7 1 90% /data" if cmd == "df" else shell(cmd, *args, **kw)

        with patch.object(self.p, "_shell", low):
            with self.assertRaisesRegex(ValueError, "1024 bytes free, need 2147483652.*--file"):
                self.p.put(path)
        with patch.dict(os.environ, STANDIN_ADB="full"):
            with self.assertRaisesRegex(RuntimeError, "phone storage full.*phone.py clean"):
                self.p.put(path)

    def test_bad_copy(self):
        path = self.host / "input"
        path.write_bytes(b"text")
        call = self.p._call

        def damage(*args, **kw):
            result = call(*args, **kw)
            if args[0] == "push":
                (self.device / args[-1].lstrip("/")).write_bytes(b"bad")
            return result

        with patch.object(self.p, "_call", damage):
            with self.assertRaisesRegex(RuntimeError, "phone sha256 mismatch.*sha256sum"):
                self.p.put(path)
        self.assertFalse((self.root / phone.digest(path)[:16]).exists())

    def test_loss(self):
        counter = self.device / "calls"
        counter.write_text("2", encoding="utf-8")
        path = self.host / "input"
        path.write_bytes(b"payload")
        with patch.dict(os.environ, STANDIN_ADB="gone@5"), patch("phone.time", wraps=time) as clock:
            clock.sleep.return_value = None
            with self.assertRaisesRegex(RuntimeError, "lost the phone.*Reconnect.*adb devices"):
                self.p.put(path)
            self.assertEqual(clock.sleep.call_count, 2)
            self.assertEqual(counter.read_text(encoding="utf-8"), "7")
            self.assertFalse((self.root / phone.digest(path)[:16]).exists())
            with self.assertRaisesRegex(RuntimeError, "lost the phone.*Reconnect.*adb devices") as exc:
                self.p.start(["true"], {}, phone.ROOT, 60)
            self.assertNotIn("EXAMPLE001", str(exc.exception))
            self.assertEqual(counter.read_text(encoding="utf-8"), "8")

    def test_reconnect(self):
        path = self.host / "input"
        path.write_bytes(b"payload")
        (self.device / "calls").write_text("2", encoding="utf-8")
        with patch.dict(os.environ, STANDIN_ADB="gone@5"), patch("phone.time", wraps=time) as clock:
            clock.sleep.side_effect = lambda _: os.environ.update(STANDIN_ADB="")
            result = self.p.put(path)
            clock.sleep.assert_called_once()
        self.assertEqual((self.device / result.lstrip("/")).read_bytes(), path.read_bytes())

    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_storage_messages(self):
        copy = self.device / self.p.put(self.model("model")).lstrip("/")
        self.again()
        self.p._read()
        (self.root / "private").mkdir()
        with patch("sys.stderr", io.StringIO()) as err, redirect_stdout(io.StringIO()) as out:
            with patch.object(self.p, "_free", side_effect=[0, 7]):
                self.p._room(7)
            self.p.clean(0)
        self.assertIn("making room", out.getvalue())
        self.assertIn("has no note", out.getvalue())
        news = [s for s in err.getvalue().splitlines() if s.startswith("phone.py: ")]
        self.assertTrue(any(copy.parent.name in s and "7 bytes" in s for s in news))
        self.assertTrue(any("private has no note" in s for s in news))

    def test_clean_twice_with_a_neighbour(self):
        old = self.device / self.p.put(self.model("old", bytes(8))).lstrip("/")
        fresh = self.device / self.p.put(self.model("fresh")).lstrip("/")
        mine = old.with_name("notes")
        mine.write_bytes(b"mine")
        os.utime(old.parent, (1, 1))
        for _ in range(2):
            self.clean(7 / phone.GB)
            self.again()
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertEqual(mine.read_bytes(), b"mine")

    def test_clean_after_a_file_went_missing(self):
        home = self.host / "program"
        home.mkdir()
        for name in ("gone", "ours", "changed"):
            (home / name).write_bytes(bytes(10))
        old = self.root / Path(self.p.put(home)).name
        fresh = self.device / self.p.put(self.model("fresh")).lstrip("/")
        stamp = self.p._kept[old.name]["changed"]
        (old / "gone").unlink()
        (old / "changed").write_bytes(b"mine")
        os.utime(old, (1, 1))
        self.clean(17 / phone.GB)
        self.assertTrue(fresh.exists())
        self.assertEqual(["changed"], os.listdir(old))
        self.p._read()
        self.assertEqual({"changed": stamp}, self.p._kept[old.name])

    def test_what_stays_does_not_count_as_gone(self):
        """A folder with older notes is the oldest. It stays, and the next one goes in its place."""
        old, middle, fresh = (self.root / Path(self.p.put(self.model(name, bytes(4096) + name.encode()))).parent.name for name in ("old", "middle", "fresh"))
        text = (self.root / ".kept").read_text(encoding="utf-8")
        number = str((old / "old").stat().st_ino)
        self.assertIn(number, text)
        (self.root / ".kept").write_text(text.replace(number, "1" + number), encoding="utf-8")
        for when, folder in enumerate((old, middle, fresh)):
            os.utime(folder, (10 + when, 10 + when))
        self.again()
        said = self.clean(9000 / phone.GB)
        self.assertEqual((True, False, True), (old.exists(), middle.exists(), fresh.exists()), said)
        self.assertNotIn("more than asked", said)
        said = self.clean(1 / phone.GB)
        self.assertRegex(said, r"\d+ bytes more than asked are still there.*" + old.name + ".*old")
        self.assertEqual((True, False), (old.exists(), fresh.exists()))

    def test_a_finished_part_goes_by_its_stamp(self):
        """Only the file that was on its way when the cable was cut is known by its name alone."""
        home, call, pushed = self.host / "program", self.p._call, []
        home.mkdir()
        for name in ("one", "two"):
            (home / name).write_bytes(b"ours")
        def stop(*args, **kw):
            done = call(*args, **kw)
            if args[0] == "push" and not pushed.append(args) and len(pushed) == 2:
                raise KeyboardInterrupt
            return done
        with patch.object(phone, "LARGE", 1), patch.object(self.p, "_call", stop), self.assertRaises(KeyboardInterrupt):
            self.p.put(home)
        folder, = self.root.glob(".partial-*")
        self.assertEqual({"one", "two"}, set(os.listdir(folder)))
        (folder / "one").write_bytes(b"mine")
        self.again()
        self.assertEqual(["one"], os.listdir(folder))

    def test_parts_go_by_their_names(self):
        """A push gives a file a new number each time. The folder for parts was made by this program, so what it noted there goes,
        and the folder goes too when the cable was cut before the first byte. A name that it did not note stays."""
        call = self.p._call
        for case in ("before", "after", "beside"):
            with self.subTest(case):
                def stop(*args, **kw):
                    if args[0] == "push":
                        if case != "before":
                            call(*args, **kw)
                        raise KeyboardInterrupt
                    return call(*args, **kw)
                with patch.object(self.p, "_call", stop), self.assertRaises(KeyboardInterrupt):
                    self.p.put(self.model("file"))
                folder, = self.root.glob(".partial-*")
                self.assertEqual([] if case == "before" else ["file"], os.listdir(folder))
                if case == "beside":
                    (folder / "notes").write_bytes(b"mine")
                    os.replace(folder / "file", self.host / "moved")
                    (folder / "file").write_bytes(b"the next push")
                self.again()
                self.assertEqual(["notes"] if case == "beside" else [], [p.name for p in self.root.glob(".partial-*/*")])
                self.assertEqual(case == "beside", folder.exists())

    def test_full_push_and_note(self):
        call = self.p._call
        failed = []
        def full(*args, **kw):
            if args[0] == "push":
                failed.append("push")
                raise RuntimeError("push full")
            if failed and ">>.kept" in args[-1]:
                failed.append("note")
                raise RuntimeError("note full")
            return call(*args, **kw)
        with patch.object(self.p, "_call", full):
            with self.assertRaisesRegex(RuntimeError, "push full"):
                try:
                    self.p.put(self.model("model"))
                finally:
                    self.p.release()
        self.assertEqual(failed, ["push", "note"])
        self.p = phone.Phone(adb=ADB)

    def test_second_name(self):
        journal = self.host / "journal"
        journal.write_bytes(b"mine")
        os.link(journal, self.root / ".kept")
        with self.assertRaisesRegex(RuntimeError, "kept.*link.*away"):
            self.p.put(self.model("file"))
        self.assertEqual(journal.read_bytes(), b"mine")

    def test_uncertain_ownership(self):
        path = self.device / self.p.put(self.model("old")).lstrip("/")
        self.p._note(path.parent.name, {"old": [7, 42]})
        said = self.clean()
        self.assertNotIn("did not put", said)
        self.assertIn(f"adb shell ls -lA {phone.ROOT}/{path.parent.name}", said)
        self.assertTrue(path.exists())

    def test_old_links_without_prepared_files(self):
        source, program = self.model("file"), phone.ROOT + "/0123/main"
        old = self.p.apart(self.p.put(source), program)
        folder = Path(old).parent.name
        with (self.root / ".kept").open("a") as notes:
            print(json.dumps(dict(folder=folder, files=self.p._files(folder))), file=notes)
        self.again()
        self.assertEqual(old, self.p.apart(self.p.put(source), program))

    def test_old_preparation(self):
        source, program = self.model("file"), phone.ROOT + "/0123/main"
        base = self.p.put(source)
        old = self.p.apart(base, program)
        folder = self.root / Path(old).parent.name
        (folder / "file.prepared").write_bytes(b"half")
        row = dict(folder=folder.name, files=self.p._files(folder.name))
        with (self.root / ".kept").open("a") as notes:
            print(json.dumps(row), file=notes)
        self.again()
        with patch.dict(os.environ, STANDIN_ADB="full"):
            self.assertEqual(self.p.put(source), base)
            new = self.p.apart(base, program)
            self.assertNotEqual(new, old)
            self.assertEqual(self.p.start(["true", new], {}, phone.ROOT, 5).exit, 0)
            self.again()
            self.assertEqual(self.p.apart(self.p.put(source), program), new)
        self.clean()
        self.assertFalse(folder.exists())

    def test_odd_stamp(self):
        source = self.model("file")
        remote = self.p.put(source)
        copy = self.device / remote.lstrip("/")
        self.p._note(copy.parent.name, {"file": [7, "123 42.123456789 2026-12-31."]})
        self.again()
        with patch.dict(os.environ, STANDIN_ADB="full"):
            self.assertEqual(remote, self.p.put(source))
        self.clean()
        self.assertTrue(copy.exists())
        copy.write_bytes(b"changed")
        self.assertNotEqual(remote, self.p.put(source))

    def test_old_phone(self):
        file = self.model("file")
        path = self.device / self.p.put(file).lstrip("/")
        row = dict(folder=path.parent.name, files={"file": [7, int(path.stat().st_mtime)]})
        (self.root / ".kept").write_text(json.dumps(row) + "\n", encoding="utf-8")
        self.again()
        with patch.dict(os.environ, STANDIN_ADB="full"):
            self.assertEqual(self.device / self.p.put(file).lstrip("/"), path)
        self.assertIn("by hand", self.clean())
        self.assertTrue(path.exists())
        self.again()
        with patch.dict(os.environ, STANDIN_ADB="full"):
            self.assertEqual(self.device / self.p.put(file).lstrip("/"), path)

    def test_phone_restored_time(self):
        file = self.model("file")
        path = self.device / self.p.put(file).lstrip("/")
        when = path.stat().st_mtime_ns
        time.sleep(.02)
        path.write_bytes(b"changed")
        os.utime(path, ns=(when, when))
        self.assertNotEqual(self.device / self.p.put(file).lstrip("/"), path)
        self.clean()
        self.assertEqual(path.read_bytes(), b"changed")

    def test_unrelated_journal(self):
        journal = self.root / ".kept"
        journal.write_bytes(b"personal notes")
        with self.assertRaisesRegex(RuntimeError, "kept.*recognize.*away"):
            self.p.put(self.model("model"))
        self.assertEqual(journal.read_bytes(), b"personal notes")

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", int)() == 0, "needs a folder that this user cannot open")
    def test_a_folder_that_cannot_be_read(self):
        """It is not said to be empty: people would delete it by hand."""
        folder = self.root / Path(self.p.put(self.model("file"))).parent.name
        (folder / "closed").mkdir()
        (folder / "closed/mine").write_bytes(b"mine")
        (folder / "closed").chmod(0)
        self.addCleanup((folder / "closed").chmod, 0o700)
        said = self.clean()
        self.assertFalse((folder / "file").exists())
        self.assertNotIn("empty", said)
        self.assertIn(folder.name + " keeps files. Check all entries", said)
        shutil.rmtree(folder / "closed", ignore_errors=True)

    @unittest.skipIf(getattr(os, "geteuid", int)() == 0, "needs a folder that this user cannot enter")
    def test_clean_cannot_enter_a_noted_folder(self):
        closed = self.device / self.p.put(self.model("closed")).lstrip("/")
        other = self.device / self.p.put(self.model("other", b"second")).lstrip("/")
        closed.parent.chmod(0)
        try:
            self.again()
            said = self.clean()
            self.assertIn(closed.parent.name + " keeps files. Check all entries", said)
            self.assertFalse(other.exists())
        finally:
            closed.parent.chmod(0o755)
        self.assertEqual(b"weights", closed.read_bytes())
        self.again()
        self.clean()
        self.assertFalse(closed.exists())

    def test_a_noted_folder_became_a_link(self):
        folder = self.root / Path(self.p.put(self.model("file"))).parent.name
        target = folder.rename(self.host / "private")
        folder.symlink_to(target)
        with patch("sys.stderr", io.StringIO()) as err:
            said = self.clean()
        self.assertIn(folder.name, said)
        self.assertIn(folder.name, err.getvalue())
        self.assertTrue(folder.is_symlink())
        self.assertEqual((target / "file").read_bytes(), b"weights")

    def test_empty_folders_are_said(self):
        folder = self.root / Path(self.p.put(self.model("file"))).parent.name
        (folder / "empty").mkdir()
        self.assertIn(folder.name + " holds nothing but empty folders", self.clean())
        self.assertTrue((folder / "empty").is_dir())

    def test_a_name_without_a_stamp(self):
        """It proves something in a folder for parts alone."""
        rows = []
        for name in (".partial-old", "0123456789abcdef"):
            (self.root / name).mkdir()
            (self.root / name / "file").write_bytes(b"content")
            rows.append(json.dumps(dict(folder=name, files={"file": None})))
        (self.root / ".kept").write_text("\n".join(rows), encoding="utf-8")
        self.assertIn("0123456789abcdef keeps files", self.clean())
        self.assertFalse((self.root / ".partial-old").exists())
        self.assertEqual(b"content", (self.root / "0123456789abcdef/file").read_bytes())

    def test_second_name_after_read(self):
        self.p._read()
        journal = self.host / "journal"
        journal.write_bytes(b"mine")
        os.link(journal, self.root / ".kept")
        with self.assertRaisesRegex(RuntimeError, "kept.*link.*away"):
            self.p.put(self.model("file"))
        self.assertEqual(journal.read_bytes(), b"mine")


if __name__ == "__main__":
    unittest.main()
