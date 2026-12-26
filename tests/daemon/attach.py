"""Headless turns over both transports, and what Ctrl-C does to them.

    python3 tests/daemon/attach.py build/daemonprobe build/attachprobe
"""

from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

from parity import call, start


def run(binary, probe):
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        with start(binary, home) as (_, r):
            env = dict(
                HOME=str(home),
                PWD=tmp,
                PATH="/usr/bin:/bin",
                OPENCODE_API_KEY="test-key",
                YOKE_OPENCODE_GO_BASE_URL=r["fake_url"],
                ATTACH_SOCKET=r["socket"],
            )
            for prompt in ("first", "second"):
                result = subprocess.run(
                    [Path(probe).resolve(), "-p", prompt],
                    env=env,
                    cwd=tmp,
                    capture_output=True,
                    timeout=12,
                )
                assert result.returncode == 0 and b"Test reply" in result.stdout, result
                sessions = call(r, "session")[1]["data"]
                assert len(sessions) == 1
                env["ATTACH_RESUME"] = sessions[0]["id"]
            assert (
                len(call(r, "session/" + env["ATTACH_RESUME"] + "/message")[1]["data"])
                == 4
            )
            del env["ATTACH_SOCKET"], env["ATTACH_RESUME"]
            env.update(ATTACH_ADDRESS=f"127.0.0.1:{r['port']}", ATTACH_TOKEN=r["token"])
            result = subprocess.run([Path(probe).resolve(), "-p", "tcp"], env=env, cwd=tmp, capture_output=True, timeout=12)
            assert result.returncode == 0 and b"Test reply" in result.stdout, result
            env["ATTACH_TOKEN"] = "wrong"
            result = subprocess.run([Path(probe).resolve(), "-p", "tcp"], env=env, cwd=tmp, capture_output=True, timeout=12)
            assert result.returncode == 1 and b"Error: " in result.stderr, result
            print("terminal attach, prompt and resume over both transports passed")


def interrupt(p, seconds):
    p.send_signal(signal.SIGINT)
    began = time.monotonic()
    out = p.communicate(timeout=seconds + 5)
    assert p.returncode == 130 and time.monotonic() - began < seconds, (p.returncode, out)


def interrupted(binary, probe):
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        home = Path(tmp) / "home"
        env = dict(HOME=str(home), PWD=tmp, PATH="/usr/bin:/bin")

        def ask():
            return subprocess.Popen([Path(probe).resolve(), "-p", "wait"], env=env, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        with start(binary, home, replies=[dict(text="slow", chunks=20, delay=1)]) as (_, r):
            env.update(ATTACH_SOCKET=r["socket"], OPENCODE_API_KEY="test-key", YOKE_OPENCODE_GO_BASE_URL=r["fake_url"])
            p = ask()
            end = time.monotonic() + 8
            while not any(s["activity"] == "Thinking" for s in call(r, "session/active")[1]["data"].values()):
                assert time.monotonic() < end
                time.sleep(0.05)
            interrupt(p, 2)
            while any(s["startedAt"] for s in call(r, "session/active")[1]["data"].values()):
                assert time.monotonic() < end, "the turn went on"
                time.sleep(0.05)
        # A daemon that accepts, and then says nothing.
        with socket.socket(socket.AF_UNIX) as silent:
            env["ATTACH_SOCKET"] = f"{tmp}/silent"
            silent.bind(env["ATTACH_SOCKET"])
            silent.listen()
            p = ask()
            peer = silent.accept()[0]
            peer.recv(1)
            time.sleep(0.2)
            interrupt(p, 1)
            peer.close()
        p = ask()
        assert p.wait(3) == 1 and b"Cannot connect" in p.stderr.read()
        p.communicate()
    print("Ctrl-C during a turn and with a silent daemon passed")


if __name__ == "__main__":
    run(*sys.argv[1:])
    interrupted(*sys.argv[1:])
