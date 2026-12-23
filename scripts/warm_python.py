#!/usr/bin/env python3
"""For the slow selftests: a script that a test runs many times, with its modules loaded once (`Warm`), and cases that run
beside the others (`beside`).

A selftest that starts the same script a hundred times spends most of its time on starting Python, on importing what
the script imports and on asking git the same things about the repository. `Warm` starts one Python that imports those
modules, and makes every run a fork of it:

    check = Warm(os.path.join(ROOT, "scripts", "session_check.py"), asked_once=ROOT)
    p = check.run([campaign_dir, "--json", out], env=env, cwd=cwd)      # as subprocess.run(..., capture_output=True, text=True)
    p.returncode, p.stdout, p.stderr
    check.close()

Each run is a process of its own: the script's file is executed as `python3 <script> <args>` executes it (its
`if __name__ == "__main__"` part too), with the arguments, the environment, the folder, the output and the exit code of
that run, and what it changes in memory ends with it. The Python it is forked from is a fresh one, so nothing the test
has patched or imported reaches the script. Runs may overlap: `run` can be called from several threads.

`also`: scripts that a run starts itself with subprocess.run([sys.executable, <script>, ...]); those are forks too.
`asked_once`: a folder that does not change while the test runs; what a run asks with `git -C <folder>` is asked once,
and every later run gets the same answer.

What a run does not do again is import the modules at the top of the scripts; a module that reads the environment while
it is imported sees the environment `Warm` was made in. A suite keeps at least one run as a plain `python3 <script>`,
which is what shows that the script starts by itself.
"""
import ast
import contextlib
import hashlib
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import traceback


class Warm:
    def __init__(self, script, also=(), asked_once=None):
        self.script = os.path.abspath(script)
        self.ctl, there = socket.socketpair()
        self.answers = tempfile.TemporaryDirectory(prefix="warm-python-")
        what = {"scripts": [self.script, *map(os.path.abspath, also)], "asked_once": asked_once, "answers": self.answers.name}
        self.server = subprocess.Popen([sys.executable, os.path.abspath(__file__), str(there.fileno()), json.dumps(what)],
                                       pass_fds=[there.fileno()], stdin=subprocess.DEVNULL)
        there.close()

    def run(self, args, cwd=None, env=None):
        """subprocess.run([sys.executable, script, *args], capture_output=True, text=True, stdin=DEVNULL)"""
        return ask(self.ctl, self.script, args, cwd, env)

    def close(self):
        self.ctl.close()
        self.server.wait()
        self.answers.cleanup()


def ask(ctl, script, args, cwd=None, env=None):
    """One run of `script` by the Python at the other end of `ctl`."""
    here, there = socket.socketpair()
    with here, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        with there:
            socket.send_fds(ctl, [b"r"], [there.fileno(), out.fileno(), err.fileno()])
        here.sendall(json.dumps({"script": script, "args": [os.fspath(a) for a in args], "cwd": os.path.abspath(cwd or "."),
                                 "env": dict(os.environ if env is None else env)}).encode())
        here.shutdown(socket.SHUT_WR)
        said = b"".join(iter(lambda: here.recv(4096), b""))
        if not said:
            raise RuntimeError(f"no answer from the Python that runs {script}")
        texts = []
        for fh in (out, err):
            fh.seek(0)
            texts.append(fh.read().decode("utf-8"))
    return subprocess.CompletedProcess([sys.executable, script, *args], json.loads(said), *texts)


def short_ways(real, ctl, what):
    """subprocess.run as a run has it: a script of `also` is a fork, a question about `asked_once` is asked once."""
    def run(cmd, *a, **k):
        plain = isinstance(cmd, list) and not a and k.get("capture_output") and k.get("text")
        if plain and cmd[:3] == ["git", "-C", what["asked_once"]] and not set(k) - {"capture_output", "text", "timeout", "cwd"}:
            path = os.path.join(what["answers"], hashlib.sha256(repr(cmd).encode()).hexdigest())
            if not os.path.exists(path):
                p = real(cmd, **k)
                with open(f"{path}.{os.getpid()}", "w") as fh:
                    json.dump([p.returncode, p.stdout, p.stderr], fh)
                os.replace(f"{path}.{os.getpid()}", path)
            with open(path) as fh:
                return subprocess.CompletedProcess(cmd, *json.load(fh))
        if plain and cmd[0] == sys.executable and cmd[1] in what["scripts"] and not set(k) - {"capture_output", "text", "timeout",
                                                                                            "cwd", "env"}:
            return ask(ctl, cmd[1], cmd[2:], k.get("cwd"), k.get("env"))
        return real(cmd, *a, **k)
    return run


def serve(ctl, what):
    """Load what the scripts import, then answer runs until the test closes its end -> in a run's own process: the script,
    ready to be executed by the last lines of this file (outside every function, as Python executes a script)."""
    own, sys.path, codes = sys.path[1:], [], {}
    for script in what["scripts"]:
        with open(script, "rb") as fh:
            tree = ast.parse(fh.read(), script)
        sys.path = [os.path.dirname(script), *own]
        # the script's own lines up to its last import: what it adds to sys.path, and its modules
        last = max(i for i, node in enumerate(tree.body) if isinstance(node, (ast.Import, ast.ImportFrom)))
        exec(compile(ast.Module(tree.body[:last + 1], []), script, "exec"), {"__name__": "warm", "__file__": script})
        codes[script] = compile(tree, script, "exec")
    from_runs, to_us = socket.socketpair()      # a run asks for the scripts of `also` here
    while True:
        ready = select.select([ctl, from_runs], [], [])[0]
        said, fds, _, _ = socket.recv_fds(ready[0], 1, 3)
        if not said:
            os._exit(0)
        if os.fork():
            for fd in fds:
                os.close(fd)
            try:
                while os.waitpid(-1, os.WNOHANG)[0]:    # the runs that are over
                    pass
            except ChildProcessError:
                pass
            continue
        ctl.close()
        from_runs.close()
        conn = socket.socket(fileno=fds[0])
        one = json.loads(b"".join(iter(lambda: conn.recv(65536), b"")))
        pid = os.fork()
        if pid:
            for fd in fds[1:]:
                os.close(fd)
            conn.sendall(json.dumps(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])).encode())
            os._exit(0)
        conn.close()
        os.dup2(fds[1], 1)
        os.dup2(fds[2], 2)
        for fd in fds[1:]:
            os.close(fd)
        os.chdir(one["cwd"])
        os.environ.clear()
        os.environ.update(one["env"])
        subprocess.run = short_ways(subprocess.run, to_us, what)
        sys.argv, sys.path = [one["script"], *one["args"]], [os.path.dirname(one["script"]), *own]
        return codes[one["script"]]


def beside(cases, tmp, fails, name=None):
    """Run `cases(tmp)` in a process of its own, a fork of the test, beside what comes next -> the function that waits for its
    end, prints what it printed and adds its failures to `fails`, the list the cases put theirs in. A crash of the cases is a
    failure too, and so is an end without a word."""
    name = name or cases.__name__
    said, before = os.path.join(tmp, name + ".said"), len(fails)
    sys.stdout.flush()
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            with open(said, "w", buffering=1) as fh, contextlib.redirect_stdout(fh), contextlib.redirect_stderr(fh):
                try:
                    cases(tmp)
                    code = 0
                except BaseException:  # noqa: BLE001 - it is in what the test prints, and the exit code says it
                    traceback.print_exc()
            with open(said + ".fails", "w") as fh:
                json.dump(fails[before:], fh)
        finally:
            os._exit(code)

    def end():
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        if os.path.exists(said):
            with open(said) as fh:
                sys.stdout.write(fh.read())
        if os.path.exists(said + ".fails"):
            with open(said + ".fails") as fh:
                fails.extend(json.load(fh))
        if code:
            fails.append(f"{name} did not run to the end (exit {code})")
            print("  FAIL " + fails[-1])
    return end


if __name__ == "__main__":
    _code = serve(socket.socket(fileno=int(sys.argv[1])), json.loads(sys.argv[2]))
    _main = type(sys)("__main__")
    _main.__file__ = sys.argv[0]
    sys.modules["__main__"] = _main
    exec(_code, _main.__dict__)
