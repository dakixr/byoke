"""The daemon's sockets and workers at their limits, and what they leave behind.

    python3 tests/daemon/transport.py build/daemonprobe
"""

import os
from pathlib import Path
import resource
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time

from parity import call, start

LINUX = sys.platform == "linux"
CLIENTS = 334


def until(check, seconds, what):
    end = time.monotonic() + seconds
    while not (found := check()):
        assert time.monotonic() < end, what
        time.sleep(0.05)
    return found


def workers(pid):
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True).stdout
    rows = [line.split(None, 2) for line in out.splitlines()]
    return [int(r[0]) for r in rows if int(r[1]) == pid and "daemon-worker" in r[2]]


def alive(pid):
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def dial(rec, request=b""):
    s = socket.create_connection(("127.0.0.1", rec["port"]), timeout=25)
    s.sendall(request)
    return s


def get(rec, path):
    return f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{rec['port']}\r\n\r\n".encode()


def read_all(s, pause=0.0):
    got = b""
    while part := s.recv(65536):
        got += part
        time.sleep(pause)
    return got


def busy(rec, folder, name="busy"):
    """Starts a turn that the model keeps waiting."""
    call(rec, "session", dict(id=name, title=name, location=dict(directory=folder), startup=True))
    assert call(rec, f"session/{name}/prompt", dict(prompt=dict(text="wait"), resume=True))[0] == 200


def ending(binary, sig):
    """However the daemon ends, no worker outlives it."""
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        home = Path(tmp) / "home"
        with start(binary, home, replies=[dict(text="slow", chunks=20, delay=1)]) as (p, rec):
            busy(rec, tmp)
            pids = until(lambda: workers(p.pid), 5, "no worker")
            began = time.monotonic()
            p.send_signal(sig)
            p.wait(5)
            assert time.monotonic() - began < 1.5
            until(lambda: not any(alive(pid) for pid in pids), 3, "a worker outlived the daemon")
            left = [n for n in ("daemon.json", "daemon.sock") if (home / ".byoke" / n).exists()]
            assert bool(left) == (sig == signal.SIGKILL), left
        # The next daemon starts over whatever is left.
        with start(binary, home) as (_, rec):
            assert call(rec, "health")[0] == 200


def limits(binary):
    _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (1024, hard))
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        home = Path(tmp) / "home"
        with start(binary, home) as (p, rec):
            data = home / ".byoke"
            assert stat.S_IMODE(data.stat().st_mode) == 0o700
            for name in ("daemon.sock", "daemon.lock", "sessions.db"):
                assert stat.S_IMODE((data / name).stat().st_mode) & 0o077 == 0, name

            def files():
                return len(os.listdir(f"/proc/{p.pid}/fd")) if LINUX else 0

            page = read_all(dial(rec, get(rec, "/")))
            assert page.startswith(b"HTTP/1.1 200") and b"text/html" in page
            large = "/assets/vendor/mermaid.min.js"
            whole = read_all(dial(rec, get(rec, large)))
            head, body = whole.split(b"\r\n\r\n", 1)
            assert f"Content-Length: {len(body)}".encode() in head and len(body) > 1_000_000

            # One that asks in pieces, one that stops talking, and one that reads slowly.
            asked = dial(rec)
            for byte in get(rec, "/api/v1/health"):
                asked.sendall(bytes([byte]))
            assert b"200" in read_all(asked).split(b"\r\n")[0]
            half = dial(rec, get(rec, large))
            half.shutdown(socket.SHUT_WR)
            assert read_all(half) == whole
            slow = socket.socket()
            slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
            slow.settimeout(10)
            slow.connect(("127.0.0.1", rec["port"]))
            slow.sendall(get(rec, large))
            began = time.monotonic()
            assert call(rec, "health")[0] == 200 and time.monotonic() - began < 0.5
            assert read_all(slow, 0.0005) == whole

            before = files()
            for n in range(400):
                s = dial(rec, get(rec, "/api/v1/health") if n % 2 else b"GET /")
                if n % 4 == 1:
                    read_all(s)
                s.close()
            until(lambda: files() <= before + 1, 3, f"{files()} files open, {before} before")

            # Silent clients take every place, and lose it after 15 seconds.
            crowd = [dial(rec) for _ in range(CLIENTS + 20)]
            time.sleep(0.5)
            for s in crowd[-20:]:
                assert s.recv(1) == b"", "a client too many was let in"
            began = time.monotonic()
            until(lambda: answered(rec), 20, "the silent clients kept their places")
            assert time.monotonic() - began > 10
            assert crowd[0].recv(1) == b""
            for s in crowd:
                s.close()
            until(lambda: files() <= before + 1, 3, "the crowd left files open")

            if LINUX:
                ticks = lambda: sum(map(int, Path(f"/proc/{p.pid}/stat").read_text().rsplit(")", 1)[1].split()[11:13]))
                used = ticks()
                time.sleep(3)
                assert ticks() - used <= 2, "an idle daemon uses the processor"


def answered(rec):
    try:
        return b"200" in read_all(dial(rec, get(rec, "/api/v1/health")))[:20]
    except OSError:
        return False


def inherited(binary):
    """Commands get the usual signals and the file limit from before the daemon raised its own."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (200, hard))
    try:
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp, start(binary, Path(tmp) / "home") as (_, rec):
            call(rec, "session", dict(id="shell", title="Shell", location=dict(directory=tmp), startup=True))
            command = "ulimit -n > limit; for s in HUP INT TERM; do sh -c \"kill -$s \\$\\$; echo $s >> survived\"; done; touch finished"
            status, answer = call(rec, "session/shell/shell", dict(command=command))
            assert status in (200, 202), answer
            until(lambda: (Path(tmp) / "finished").exists(), 8, "the command did not finish")
            assert (Path(tmp) / "limit").read_text().strip() == "200"
            assert not (Path(tmp) / "survived").exists(), (Path(tmp) / "survived").read_text()
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGKILL):
        ending(sys.argv[1], sig)
    print("No worker outlives the daemon")
    inherited(sys.argv[1])
    print("Commands get the usual signals and file limit")
    limits(sys.argv[1])
    print("Slow, silent and half-closed clients, client limit and open files passed")
