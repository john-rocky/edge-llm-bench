"""One download or count. The parent stops the queue before it closes this child's pipe."""
import ctypes
import json
import os
from pathlib import Path
import re
import signal
import sys
import threading
import time
import traceback


def windows_job():
    """Put this process and every engine it starts in a kill-on-close Job Object."""
    from ctypes import wintypes as w

    class Limits(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", w.DWORD),
                    ("working_set", ctypes.c_size_t * 2), ("active", w.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD),
                    ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = w.HANDLE
    job = w.HANDLE(kernel.CreateJobObjectW(None, None))
    limits = Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (job and kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, w.HANDLE(-1))):
        raise ctypes.WinError(ctypes.get_last_error())
    # This process owns the only handle. Windows closes it even on TerminateProcess.


def guard():
    if os.name == "nt":
        sys.path.insert(0, str(Path(__file__).parent / "lib/windows"))
        windows_job()
        # If the queue itself dies, closing its pipe ends the job.
        def listen():
            try:
                while os.read(0, 256):
                    pass
            finally:
                os._exit(1)
        threading.Thread(target=listen, daemon=True).start()
    else:
        # Killing wsl.exe alone can leave Linux processes alive. Keep an independent
        # reader inside the distribution, with a deadline even if the pipe stays open.
        import select
        if os.getpgrp() != os.getpid():
            os.setpgid(0, 0)
        group = os.getpid()
        if not os.fork():
            try:
                end = time.monotonic() + 9
                while os.getppid() == group and time.monotonic() < end:
                    if select.select([0], [], [], 1)[0]:
                        if not os.read(0, 256):
                            break
                        end = time.monotonic() + 9
            finally:
                os.killpg(group, signal.SIGKILL)


def bindings(runtime, ask=False):
    """Make one call that needs the native library."""
    if runtime == "litert-lm":
        import litert_lm
        from litert_lm import Engine, _ffi
        litert_lm.set_min_log_severity(litert_lm.LogSeverity.VERBOSE if ask else litert_lm.LogSeverity.INFO)
    elif runtime == "mlx-swift":
        import mlx.core as mx
        from mlx_lm import load, stream_generate
        mx.set_default_device(mx.gpu)
        mx.eval(mx.ones((1,)))


def main(action, plan):
    try:
        guard()
    except Exception:
        from windows_answer_files import GUARD
        traceback.print_exc()
        return GUARD
    from bench_common import file_check
    from windows_answer_files import answers, fetch, problem, VERSION, RETRY, MACHINE, LOAD, maths
    token = file_check.set(False)  # The guard ends this process if the parent stops.
    try:
        if os.name != "nt" and action != "fetch":
            plan.with_suffix(".started").touch()
        job = json.loads(plan.read_bytes())
        f = job["file"]
        if action == "fetch":
            source = plan.parent / job["folder"]
            return fetch(f, source, source.with_suffix(".json"), job["floor"], job["limit"], job.get("pace"))
        machine = maths.reply_identity(f, "gpu", 1)["machine"]
        if (not isinstance(machine, str) or len(machine) > 160 or not machine.isprintable()
                or not re.fullmatch(maths.WORDS["machine"], machine)):
            return MACHINE
        try:
            setup = answers.program(f, plan.parent, "gpu") if answers.installed(f["runtime"]) else None
            if setup and setup.engine == job.get("version", setup.engine):
                bindings(f["runtime"], ask=action == "ask")
        except Exception as exc:
            traceback.print_exc()
            return problem(exc) or LOAD
        version = setup.engine if setup else "missing"
        if action == "version" or version != job["version"]:
            maths.write(plan.with_suffix(".version"), version)
            return 0 if action == "version" else VERSION

        f.update(source_directory=str(plan.parent / job["folder"]), file=f["file"].split("/")[-1])
        path = plan.with_suffix(".plan")
        maths.write(path, f)
        out = plan.parent / job["replies"]
        args = answers.arguments(["--missing", "--file-plan", str(path), "--backend", "gpu",
                                  "--out", str(out), "--results", str(out / "results")])
        # Use the same checks and asker as --file-plan, with the original exceptions.
        f = answers.file_plan(args, raise_io=True)

        def loaded():
            # Keep even a one-question launch alive until the parent has seen the engine.
            (out / "ready").touch()
            while not (out / "confirmed").exists():
                time.sleep(.1)

        setup.cache_dir = ":nocache"
        setup.raise_io = True
        setup.loading = (out / "loading").touch
        setup.loaded = loaded
        answers.measure(f, args, setup, maths.questions(maths.COUNT), float("inf"))
        return 0
    except answers.BadDownload:
        return RETRY
    except Exception as exc:
        if status := problem(exc):
            traceback.print_exc()
            return status
        raise
    finally:
        file_check.reset(token)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], Path(sys.argv[2]).absolute()))
