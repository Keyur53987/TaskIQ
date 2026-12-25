"""Portable web entry point: honor Render PORT without shell expansion or proxy trust."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def command():
    port = int(os.getenv("PORT", "8000"))
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be between 1 and 65535")
    workers = "1" if os.getenv("RUN_DELIVERY_WORKER", "false").lower() == "true" else "2"
    return [sys.executable, "-m", "uvicorn", "main:app", "--host", "0.0.0.0",
            "--port", str(port), "--workers", workers, "--no-access-log",
            "--no-proxy-headers", "--limit-concurrency", "100", "--timeout-keep-alive", "5"]


def supervise(commands, *, shutdown_seconds=20):
    """One prototype web instance plus a separate durable-job process.

    Fail the service if either process exits, and terminate both on SIGTERM.
    The database owns recovery; no jobs live solely in process memory.
    """
    children, stopping, previous = [], False, {}

    def stop(*_):
        nonlocal stopping
        stopping = True

    def terminate_children():
        for child in children:
            if child.poll() is None:
                child.terminate()
        deadline = time.monotonic() + shutdown_seconds
        for child in children:
            if child.poll() is None:
                try:
                    child.wait(timeout=max(0, deadline-time.monotonic()))
                except subprocess.TimeoutExpired:
                    child.kill()
        for child in children:
            child.wait()

    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, stop)
        for argv in commands:
            children.append(subprocess.Popen(argv))
            if stopping:
                return 0
        while not stopping:
            for child in children:
                status = child.poll()
                if status is not None:
                    # A clean worker exit is also unexpected in continuous mode.
                    return status if status > 0 else 1
            time.sleep(.25)
        return 0
    finally:
        terminate_children()
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    argv = command()
    if os.getenv("RUN_DELIVERY_WORKER", "false").lower() == "true":
        worker = str(Path(__file__).resolve().with_name("delivery_worker.py"))
        raise SystemExit(supervise([argv, [sys.executable, worker]]))
    os.execv(argv[0], argv)
