"""How byoke holds up as conversations grow and agents multiply. Linux only.

    python3 tests/bench/scale.py BYOKE [long] [agents]

`long` grows one conversation and times a turn at each size: until the model has the request, and
until the turn is saved. Meanwhile another client asks the daemon for its health, and the slowest
answer is what every other session would wait. `agents` runs delegates at once and adds up the
memory of the daemon and its workers. PSS splits shared pages between their users.
"""

import http.client
import json
import os
from pathlib import Path
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FILE_BYTES = 2500
CALLS = 4
MEASURED = 15


class Model(ThreadingHTTPServer):
    """Reads a request, notes when, and answers at once: four reads, and then some text."""

    request_queue_size = 512
    daemon_threads = True

    def __init__(self):
        self.arrived, self.sizes, self.hold = [], [], 0
        super().__init__(("127.0.0.1", 0), Handler)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.arrived.append(time.perf_counter())
        self.server.sizes.append(len(body))
        time.sleep(self.server.hold)
        after_tools = body.rfind(b'"tool_call_id"') > body.rfind(b'"role":"user"')
        if after_tools or self.server.hold or b'"tools"' not in body:
            delta = {"content": "An answer of some length. " * 60}
        else:
            delta = {"tool_calls": [{"index": i, "id": f"c{time.time_ns()}_{i}", "type": "function",
                                     "function": {"name": "read", "arguments": json.dumps({"path": f"f{i}.txt"})}} for i in range(CALLS)]}
        events = [{"choices": [{"index": 0, "delta": delta}]}, {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if "tool_calls" in delta else "stop"}]},
                  {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 20, "total_tokens": 1020}}]
        data = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events) + b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Daemon:
    def __init__(self, binary):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="byoke-scale-")
        self.home, self.work = Path(self.tmp.name, "home"), Path(self.tmp.name, "work")
        Path(self.home, ".byoke").mkdir(parents=True, mode=0o700)
        self.work.mkdir()
        for i in range(CALLS):
            Path(self.work, f"f{i}.txt").write_text(("word " * 15 + "\n") * (FILE_BYTES // 76))
        self.model = Model()
        threading.Thread(target=self.model.serve_forever, daemon=True).start()
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "LANG": "C.UTF-8", "OPENCODE_API_KEY": "test",
               "YOKE_OPENCODE_GO_BASE_URL": f"http://127.0.0.1:{self.model.server_address[1]}"}
        self.process = subprocess.Popen([binary, "serve", "--daemon", "--port", "0", "--no-idle-exit"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        record = Path(self.home, ".byoke/daemon.json")
        while True:
            try:
                self.record = json.loads(record.read_text())
                self.call("health")
                break
            except (OSError, ValueError):
                time.sleep(0.01)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.process.send_signal(signal.SIGTERM)
        self.process.wait(20)
        self.model.shutdown()
        self.tmp.cleanup()

    def call(self, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.record["port"], timeout=60)
        c.request("GET" if body is None else "POST", "/api/v1/" + path, None if body is None else json.dumps(body),
                  {"Authorization": "Bearer " + self.record["token"], "Content-Type": "application/json"})
        r = c.getresponse()
        data = json.loads(r.read())
        c.close()
        assert r.status == 200, data
        return data["data"]

    def session(self, name):
        self.call("session", dict(id=name, title=name, location=dict(directory=str(self.work)), startup=True))

    def pids(self):
        out = [self.process.pid]
        for pid in out:
            out += map(int, Path(f"/proc/{pid}/task/{pid}/children").read_text().split())
        return out


def pss(pid):
    for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        if line.startswith("Pss:"):
            return int(line.split()[1]) / 1024
    return 0


def cpu(pid):
    return sum(map(int, Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[11:13])) / os.sysconf("SC_CLK_TCK")


def long(binary):
    print(f"{'size':>8} {'entries':>7} {'to model':>9} {'turn':>8} {'stall':>8} {'daemon cpu':>10} {'messages':>9} {'daemon':>8} {'worker':>8}")
    with Daemon(binary) as d:
        d.session("s")
        stop, delays = threading.Event(), []

        def watch():
            while not stop.is_set():
                began = time.perf_counter()
                d.call("health")
                delays.append(time.perf_counter() - began)
                time.sleep(0.002)

        def turn():
            began, seen = time.perf_counter(), len(d.model.arrived)
            d.call("session/s/prompt", dict(prompt=dict(text="Look at these files again and say what changed.")))
            after = d.call("session/s/wait?timeoutMs=60000", {})
            assert after["state"] == "idle", (turns, d.model.sizes[-4:], after)
            return d.model.arrived[seen] - began, time.perf_counter() - began

        turns = 0
        for target in (0, 30, 65):  # A little more would be compacted.
            while turns < target:
                turn()
                turns += 1
            delays.clear()
            stop.clear()
            watcher = threading.Thread(target=watch)
            watcher.start()
            before = cpu(d.process.pid)
            times = [turn() for _ in range(MEASURED)]
            spent = (cpu(d.process.pid) - before) / MEASURED
            stop.set()
            watcher.join()
            turns += MEASURED
            read = []
            for _ in range(5):
                began = time.perf_counter()
                d.call("session/s/message?limit=100")
                read.append(time.perf_counter() - began)
            ms = lambda values: f"{statistics.median(values) * 1000:.1f} ms"
            entries = d.call("session/s")["tree"]["entryCount"]
            workers = d.pids()[1:]
            print(f"{max(d.model.sizes[-3:]) // 1024:>5} KB {entries:>7} {ms([t[0] for t in times]):>9} {ms([t[1] for t in times]):>8} {max(delays) * 1000:>5.1f} ms {spent * 1000:>7.0f} ms"
                  f" {ms(read):>9} {pss(d.process.pid):>5.1f} MB {max(map(pss, workers), default=0):>5.1f} MB", flush=True)


def agents(binary):
    for count in (10, 60):
        with Daemon(binary) as d:
            d.session("root")
            d.model.hold = 8
            began = time.perf_counter()
            for n in range(count):
                d.call("session/root/task", dict(task=f"part {n}"))
            while len(d.model.arrived) < count:
                time.sleep(0.01)
            ready = time.perf_counter() - began
            time.sleep(0.5)
            main, *workers = d.pids()
            sizes = [pss(p) for p in workers]
            private = [sum(int(line.split()[1]) for line in Path(f"/proc/{p}/smaps_rollup").read_text().splitlines() if line.startswith("Private_")) / 1024 for p in workers]
            print(f"{count} agents: all with the model after {ready * 1000:.0f} ms, daemon {pss(main):.1f} MB, workers {sum(sizes):.0f} MB ({statistics.median(sizes):.1f} each, {statistics.median(private):.1f} of its own)", flush=True)


if __name__ == "__main__":
    which = sys.argv[2:] or ["long", "agents"]
    if "long" in which:
        long(sys.argv[1])
    if "agents" in which:
        agents(sys.argv[1])
