"""Sample a Python engine from a separate interpreter so generation never shares its GIL."""
import json
import os
import select
import subprocess
import sys
import time


def sample(pid, parent=None):
    parent = parent or pid
    import ctypes
    import statistics
    # Only the runner writes this pipe. EOF ends the child even if the runner was killed mid-pass.
    readings = []
    error = None
    while os.getppid() == parent:
        command = None
        if select.select([0], [], [], 0.1)[0]:
            command = os.read(0, 1)
            if not command or os.getppid() != parent:
                return
        elif not readings or error:
            continue
        if not error:
            try:
                from mac_rusage import pid_rusage
                info = pid_rusage(pid)
                if info is None:
                    code = ctypes.get_errno()
                    error = "proc_pid_rusage failed: " + (os.strerror(code) if code else "no reading")
                elif not info.ri_phys_footprint or not info.ri_lifetime_max_phys_footprint:
                    error = "proc_pid_rusage returned an empty footprint"
                else:
                    readings.append(info.ri_phys_footprint / (1 << 20))
            except (ImportError, OSError, AttributeError) as exc:
                error = f"proc_pid_rusage unavailable (requires macOS): {exc}"
        if command is None:
            continue
        if error:
            print(json.dumps({"error": error}), flush=True)
            return
        if command == b"+":
            print("{}", flush=True)  # acknowledge the opening read before the runner starts its clock
        else:
            print(json.dumps(dict(memoryPeakDuringDecodeMB=max(readings), memoryMedianMB=statistics.median(readings[1:-1] or readings),
                                  memorySampleCount=len(readings),
                                  memoryLifetimePeakMB=info.ri_lifetime_max_phys_footprint / (1 << 20))), flush=True)
            readings = []


class FootprintSampler:
    def __init__(self, pid=None):
        self.pid = pid or os.getpid()

    def __enter__(self):
        self.error = self.child = None
        try:
            self.child = subprocess.Popen([sys.executable, "-S", __file__, str(self.pid), str(os.getpid())],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        except OSError as exc:
            self.error = f"could not start footprint sampler: {exc.strerror}"
        return self

    def exchange(self, command):
        if self.error:
            return {}
        try:
            self.child.stdin.write(command)
            deadline = time.monotonic() + 5
            line = bytearray()
            while not line.endswith(b"\n"):
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([self.child.stdout], [], [], left)[0]:
                    self.error = "footprint sampler timed out"
                    self.child.kill()
                    self.child.wait()
                    return {}
                part = self.child.stdout.read(4096)
                if not part:
                    raise ValueError("incomplete reply")
                line.extend(part)
            reply = json.loads(line)
            self.error = reply.pop("error", None)
            return reply
        except (OSError, ValueError):
            self.error = "footprint sampler exited without a reading"
            return {}

    def begin(self):
        self.exchange(b"+")

    def end(self):
        return self.exchange(b"-")

    def __exit__(self, *exc):
        if self.child:
            self.child.stdin.close()
            self.child.stdout.close()
            try:
                self.child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()


if __name__ == "__main__":
    sample(*map(int, sys.argv[1:]))
