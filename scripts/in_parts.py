"""Run a test file in parts. Call main() from its driver, or main(cases, run) for named cases."""
import argparse
import atexit
import concurrent.futures
from importlib import import_module
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def once():
    """Let children reuse the code of a module even when its path changes."""
    folder = os.environ.get("BENCH_TEST_COMPILED")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        os.environ["BENCH_TEST_COMPILED"] = os.path.abspath(folder)
    else:
        tmp = tempfile.TemporaryDirectory(prefix="compiled-")
        atexit.register(tmp.cleanup)
        os.environ["BENCH_TEST_COMPILED"] = tmp.name
    site = str(HERE / "testdata/once")
    paths = os.environ["PYTHONPATH"].split(os.pathsep) if "PYTHONPATH" in os.environ else []
    os.environ["PYTHONPATH"] = os.pathsep.join([site, *(p for p in paths if p != site)])


def command(file):
    return [sys.executable, *(["-B"] if sys.dont_write_bytecode else []), str(file), *sys.argv[1:]]


def small_checkout():
    from frozen_records import checkout
    file = Path(sys.argv[0]).resolve().relative_to(HERE.parent)
    root = checkout(small=True)
    env = dict(os.environ, BENCH_TEST_SMALL=str(root))
    if env.get("BENCH_TEST_COMPILED"):
        env["BENCH_TEST_COMPILED"] = os.path.abspath(env["BENCH_TEST_COMPILED"])
    return subprocess.call(command(root / file), cwd=root, env=env)


def together(names, jobs, isolated):
    """Run several groups per worker. Only the driver that finished can say how many ran."""
    groups = len(names) if isolated else min(len(names), 4 * jobs if jobs > 1 else 1)
    file = Path(sys.argv[0]).resolve()
    ran, failed = 0, False
    with tempfile.TemporaryDirectory(prefix="groups-") as tmp:
        def one(i):
            report = Path(tmp, str(i))
            env = dict(os.environ, BENCH_TEST_GROUP=f"{i}/{groups}", BENCH_TEST_REPORT=str(report))
            output = dict(stdout=subprocess.PIPE, stderr=subprocess.STDOUT) if jobs > 1 else {}
            p = subprocess.run(command(file), env=env, text=True, errors="replace", **output)
            count = report.read_text() if report.exists() else ""
            return p, int(count) if count.isdecimal() else 0

        with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
            pending = {pool.submit(one, i): names[i::groups] for i in range(groups)}
            for done in concurrent.futures.as_completed(pending):
                group = pending[done]
                p, count = done.result()
                if p.stdout:
                    print(p.stdout, end="", flush=True)
                ran += count
                if p.returncode or count != len(group):
                    failed = True
                    if jobs > 1 or len(group) == 1 or count != len(group):
                        print(f"FAILED ({count} of {len(group)} ran): {', '.join(group)}", flush=True)
    return int(failed), ran


def main(cases=None, run=None, *, small=False, jobs=1, isolated=False, argv=None, **options):
    """Return the exit code. Named files may give a parser of the remaining arguments as cases."""
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--part", default="1/1")
    parser.add_argument("--names", action="store_true")
    parser.add_argument("--jobs", type=int, default=jobs)
    args, rest = parser.parse_known_args(argv)
    if not re.fullmatch(r"[0-9]+/[0-9]+", args.part):
        parser.error("--part needs K/N")
    k, n = map(int, args.part.split("/"))
    if not 1 <= k <= n or args.jobs < 1:
        parser.error("--part needs 1 <= K <= N and --jobs needs a positive number")
    if not args.names:
        if small and os.environ.get("BENCH_TEST_SMALL") != str(HERE.parent):
            return small_checkout()
        once()

    def selected(names, execute):
        names = names[k - 1::n]
        if not names:
            parser.error(f"--part {args.part} is empty")
        if args.names:
            print(*names, sep="\n")
            return 0
        group = os.environ.pop("BENCH_TEST_GROUP", None)
        if group:
            i, groups = map(int, group.split("/"))
            report = Path(os.environ.pop("BENCH_TEST_REPORT"))
            code, ran = execute(names[i::groups])
            report.write_text(str(ran))
            return code
        # Even a single process can exit with zero before the last test.
        code, ran = together(names, args.jobs, isolated)
        print(f"{ran} of {len(names)} cases ran", flush=True)
        return int(bool(code) or ran != len(names))

    if cases is not None:
        if callable(cases):
            cases = cases(rest)
        elif rest:
            parser.error("unrecognized arguments: " + " ".join(rest))
        return selected(list(cases), lambda names: (run(names), len(names)))

    unittest = import_module("unittest")

    def tests(suite):
        for test in suite:
            if isinstance(test, unittest.TestSuite):
                yield from tests(test)
            else:
                yield test

    class Program(unittest.TestProgram):
        def runTests(self):
            discovered = list(tests(self.test))
            names = [test.id().removeprefix("__main__.") for test in discovered]
            by_name = dict(zip(names, discovered))

            def execute(names):
                missing = dict.fromkeys(names)

                class Result(unittest.TextTestResult):
                    def startTest(self, test):
                        missing.pop(test.id().removeprefix("__main__."), None)
                        super().startTest(test)

                class Runner(unittest.TextTestRunner):
                    resultclass = Result

                self.testRunner = Runner
                self.test = unittest.TestSuite(by_name[name] for name in names)
                super(Program, self).runTests()
                if missing:
                    print("Did not run: " + ", ".join(missing), file=sys.stderr)
                return int(not self.result.wasSuccessful()), self.result.testsRun

            self.code = selected(names, execute)

    return Program(argv=[sys.argv[0], *rest], exit=False, **options).code
