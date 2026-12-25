#!/usr/bin/env python3
"""adb_throttle — a byte-rate limit on what this Mac sends to the phones behind the Windows PC's adb server.

The two Pixels hang on the Windows PC; the Mac reaches the PC's adb server through a local port that ssh forwards to
the PC (dashboard_job.PC_ADB_SOCKET). While that link is a wireless one it is shared with other work on the
PC, so the model files the job pushes to those phones are held to a total rate (schedule.json `pc_send_limit`,
docs/dashboard-recurring-job-v1.md §13). adb push has no rate option, so the limit sits in front of the socket: a
local TCP proxy that forwards every adb connection to the PC's server unchanged, and lets the bytes it sends toward
the PC go no faster than a token bucket allows. The bucket is a small file under a flock: every process that names
the same file and rate shares the one budget (the job of each phone, the evening step), whatever runs it.

  python3 scripts/adb_throttle.py serve <target socket, tcp:HOST:PORT> <MB/s> <bucket file>
      runs a proxy until killed; prints "tcp:127.0.0.1:<port>", the ADB_SERVER_SOCKET to use.

While a timing run uses this computer (TimingRun: a file says so) a proxy that was given that file holds the model files
back: the connection stays open, nothing of the file goes on, and it goes on at the rate when the file is empty again. To
adb that is a slow link.

The bytes the phones send back (records, logs) are not limited.
"""
import fcntl
import os
import re
import socket
import struct
import sys
import threading
import time

CHUNK = 64 * 1024
# what a connection may send while a timing run is on: commands and small inputs pass (a file check that waited would look
# like a phone that does not answer), a model file stops here
SMALL = 1024 * 1024


class Bucket:
    """A token bucket shared through a file: `rate` bytes a second, at most `burst` bytes at once (1 s of rate).
    The file holds "<tokens> <time>"; each take refills it by the time since, under an exclusive flock."""

    def __init__(self, path, rate, burst=None):
        self.path, self.rate = path, float(rate)
        self.burst = float(burst if burst is not None else max(self.rate, CHUNK))

    def _try(self, want):
        """Take `want` bytes now -> 0.0, or the seconds until they are there (nothing taken)."""
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            now = time.time()
            try:
                tokens, then = (float(x) for x in os.pread(fd, 128, 0).decode().split())
                tokens = min(self.burst, tokens + max(now - then, 0.0) * self.rate)
            except ValueError:
                tokens = self.burst
            wait = 0.0
            if tokens >= want:
                tokens -= want
            else:
                wait = (want - tokens) / self.rate
            data = f"{tokens:.1f} {now:.6f}".encode()
            os.ftruncate(fd, 0)
            os.pwrite(fd, data, 0)
            return wait
        finally:
            os.close(fd)

    def take(self, n, stop=None):
        """Block until `n` bytes may go (taken in pieces of at most the burst) -> True; False, at once, when the event
        `stop` is set meanwhile (what was taken is spent)."""
        stop = threading.Event() if stop is None else stop
        while n > 0:
            if stop.is_set():
                return False
            want = min(n, self.burst)
            wait = self._try(want)
            if wait <= 0:
                n -= want
            else:
                stop.wait(min(wait, 1.0))
        return True


class TimingRun:
    """The file that says a timing run is using this computer: one is on while the file holds a line. A line that names a
    process ("pid N") which is gone says nothing any more. A run that only checks answers and times nothing has its line
    in a second file too, the first one's name with ".accuracy" added, or ".gpu-alone" when it wants the GPU for itself:
    then none is on."""

    ANSWERS = (".accuracy", ".gpu-alone")
    POLL_S = 1.0

    def __init__(self, path):
        self.path, self.read_at, self.last = path, None, False

    def on(self):
        """Whether one is on; the file is read once every POLL_S at most."""
        now = time.monotonic()
        if self.read_at is None or now - self.read_at >= self.POLL_S:
            self.last, self.read_at = self._read(), now
        return self.last

    @staticmethod
    def _line(path):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                return fh.read(4096).strip()
        except OSError:
            return ""

    def _read(self):
        line = self._line(self.path)
        pid = re.search(r"\bpid[ =](\d+)\b", line)
        if pid:
            try:
                os.kill(int(pid[1]), 0)
            except (ProcessLookupError, OverflowError):
                return False
            except OSError:
                pass    # it lives, another user's
        return bool(line) and line not in [self._line(self.path + end) for end in self.ANSWERS]


def parse_socket(spec):
    """'tcp:HOST:PORT' (ADB_SERVER_SOCKET's form) -> (host, port)."""
    kind, _, rest = spec.partition(":")
    host, _, port = rest.rpartition(":")
    if kind != "tcp" or not host or not port.isdigit():
        raise ValueError(f"not a tcp:HOST:PORT socket: {spec!r}")
    return host, int(port)


def end_listener(sock, thread):
    """Close the listener `sock` whose `thread` waits in accept(), and see that thread out. Closed under it, on Linux, the
    thread stays in the call; when any signal makes the kernel start the call again it asks by the descriptor's number,
    which a later listener may have by then, and takes a connection of that one."""
    try:
        sock.shutdown(socket.SHUT_RDWR)
        thread.join(10)
    except OSError:
        pass    # macOS: close() itself ends the waiting call
    sock.close()
    thread.join(10)


class Connection:
    """One adb connection through the proxy: the client's socket and the one to the target, and the two pumps between
    them. It ends when both pumps have: an end of input on one side is passed on as such (the other direction goes on:
    adb closes one way first), anything else ends both ways at once (cancel)."""

    def __init__(self, client, target):
        self.socks = (client, target)
        self.stop = threading.Event()
        self.ended = threading.Event()
        self.pumps, self.lock, self.up = 2, threading.Lock(), 0

    def cancel(self):
        """End it now, whatever the pumps are doing: one that waits for its turn in the bucket sends nothing more, and
        what the target has not taken is dropped (a reset, not a flush)."""
        self.stop.set()
        for s in self.socks:
            for call in (lambda s=s: s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)),
                         lambda s=s: s.shutdown(socket.SHUT_RDWR)):
                try:
                    call()
                except OSError:
                    pass

    def pump_over(self):
        """A pump has ended -> whether it was the last: the sockets are closed then."""
        with self.lock:
            self.pumps -= 1
            if self.pumps:
                return False
        for s in self.socks:
            try:
                s.close()
            except OSError:
                pass
        self.ended.set()
        return True


class Proxy:
    """Listens on 127.0.0.1 (a free port) and forwards each connection to `target`; what goes toward the target draws
    on `bucket` (None: no limit), and past SMALL bytes of a connection it waits while `timing` (TimingRun, None: nothing
    to wait for) is on; paused() says how long in all. Daemon threads: it lives as long as the process that started it. A
    send that must stop is stopped here too (drop_connections): its client's end alone would leave a chunk waiting for the
    bucket or for a timing run's end."""

    def __init__(self, target, bucket, timing=None):
        self.target, self.bucket, self.timing = parse_socket(target), bucket, timing
        self.held, self.held_since, self.held_s = 0, 0.0, 0.0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        self.socket = f"tcp:127.0.0.1:{self.port}"
        self.sent = 0
        self.open, self.lock = set(), threading.Lock()
        self.accepting = threading.Thread(target=self._accept, daemon=True)
        self.accepting.start()

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            try:
                u = socket.create_connection(self.target, timeout=20)
                u.settimeout(None)
            except OSError:
                c.close()
                continue
            conn = Connection(c, u)
            with self.lock:
                self.open.add(conn)
            threading.Thread(target=self._pump, args=(c, u, True, conn), daemon=True).start()
            threading.Thread(target=self._pump, args=(u, c, False, conn), daemon=True).start()

    def _pump(self, src, dst, up, conn):
        over = False    # the input's own end, not an error or a cancel
        try:
            while not conn.stop.is_set():
                data = src.recv(CHUNK)
                if not data:
                    over = True
                    break
                if up and not self._may_go(len(data), conn):
                    break
                dst.sendall(data)
                if up:
                    self.sent += len(data)
        except OSError:
            pass
        finally:
            if over and not conn.stop.is_set():
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
            else:
                conn.cancel()
            if conn.pump_over():
                with self.lock:
                    self.open.discard(conn)

    def _may_go(self, n, conn):
        """Wait until `n` more bytes of `conn` may go to the target: first for the end of a timing run, then for the
        bucket. False: the connection was ended meanwhile, or the target ended its side during the pause (the phone is
        gone: the client hears so at once, not when the timing run is over)."""
        conn.up += n
        if self.timing is not None and conn.up > SMALL and self.timing.on():
            with self.lock:
                if not self.held:
                    self.held_since = time.monotonic()
                self.held += 1
            try:
                while self.timing.on() and not conn.stop.wait(self.timing.POLL_S):
                    if conn.pumps < 2:
                        return False
            finally:
                with self.lock:
                    self.held -= 1
                    if not self.held:
                        self.held_s += time.monotonic() - self.held_since
        if conn.stop.is_set():
            return False
        return self.bucket is None or self.bucket.take(n, conn.stop)

    def paused(self):
        """Seconds a timing run has held a connection back so far, a pause that lasts still included."""
        with self.lock:
            return self.held_s + (time.monotonic() - self.held_since if self.held else 0.0)

    def drop_connections(self, wait=5.0):
        """End every open connection -> how many there were. When it returns nothing of them goes toward the target any
        more (at most `wait` seconds are waited for the pumps to see it)."""
        with self.lock:
            conns = list(self.open)
        for c in conns:
            c.cancel()
        end = time.monotonic() + wait
        for c in conns:
            c.ended.wait(max(end - time.monotonic(), 0.0))
        return len(conns)

    def close(self):
        """Stop listening and end what is open."""
        end_listener(self.sock, self.accepting)
        self.drop_connections()


def main(argv):
    if len(argv) != 5 or argv[1] != "serve":
        raise SystemExit(__doc__)
    p = Proxy(argv[2], Bucket(argv[4], float(argv[3]) * 1e6))
    print(p.socket, flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
