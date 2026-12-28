"""Start, query and stop one local llama-server on a Unix socket or a TCP port."""
import contextlib
import http.client
import json
import socket
import subprocess
import tarfile
import time

ANSWER_SECONDS = 600


class StartDied(ValueError):
    """An engine ended before its runs were through. That start leaves no record, and its round runs once more."""


def request(sock, route, payload=None, *, stream=False):
    tcp = isinstance(sock, tuple)
    connection = http.client.HTTPConnection(*(sock if tcp else ("localhost",)), timeout=ANSWER_SECONDS)
    try:
        if not tcp:
            connection.sock = socket.socket(socket.AF_UNIX)
            connection.sock.settimeout(ANSWER_SECONDS)
            connection.sock.connect(str(sock))
        if payload is None:
            connection.request("GET", route)
        else:
            connection.request("POST", route, json.dumps(payload), {"Content-Type": "application/json"})
        response = connection.getresponse()
        data = response.read().decode("utf-8") if stream else json.load(response)
        if response.status == 503 and route == "/health":
            return None
        if response.status != 200:
            raise ValueError(f"{route} HTTP {response.status}: {data}")
        return data
    finally:
        connection.close()


@contextlib.contextmanager
def running(server, health):
    """Wait for the model to load. Reap the child on every way out, including a failed load."""
    try:
        deadline = time.monotonic() + 300
        while server.poll() is None and time.monotonic() < deadline:
            try:
                if health():
                    break
            except (FileNotFoundError, ConnectionRefusedError):
                pass
            time.sleep(0.2)
        else:
            if server.poll() is not None:
                raise StartDied(f"llama.cpp ended while it loaded the file (exit code {server.poll()})")
            raise ValueError("llama.cpp did not load the file in 5 minutes")
        yield server
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def unpack(path, directory):
    with tarfile.open(path) as archive:     # Python has the filter from 3.11.4 on, and Debian 12 has 3.11.2
        archive.extractall(directory, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))


def version(binary, env):
    return subprocess.check_output([binary, "--version"], env=env, text=True, errors="replace", stderr=subprocess.STDOUT, timeout=30)
