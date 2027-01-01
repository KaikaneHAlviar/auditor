"""Runs as PID 1 inside the container. Sent as text, standard library only, never imported by the host.

Standard input is an 8-byte length, a tar of the project, then silence. End of file means the host has gone.
When PID 1 exits the kernel ends everything else in the container, so no test can outlive the run.
"""

import ctypes
import io
import os
import resource
import subprocess
import sys
import tarfile
import threading
import time

PASSED, FAILED, BROKEN, MEMORY, OUTPUT, TIMEOUT, SUPERVISOR = 20, 21, 22, 122, 123, 124, 125


def memory_in_use():
    """Anonymous memory plus swap. wslc applies no limit to swap, so the engine's own limit is not enough."""
    with open("/sys/fs/cgroup/memory.stat") as lines:
        stat = dict(line.split() for line in lines)
    with open("/sys/fs/cgroup/memory.swap.current") as swap:
        return int(stat["anon"]) + int(stat["shmem"]) + int(swap.read())


def watch_memory(limit):
    try:
        while memory_in_use() <= limit:
            time.sleep(0.2)
    except BaseException:
        os._exit(SUPERVISOR)
    os._exit(MEMORY)


def watch_host():
    sys.stdin.buffer.read(1)
    os._exit(SUPERVISOR)


def main():
    seconds, output_limit, memory = (int(value) for value in sys.argv[1:4])
    threading.Timer(seconds, os._exit, (TIMEOUT,)).start()
    size = int.from_bytes(sys.stdin.buffer.read(8), "big")
    data = sys.stdin.buffer.read(size)
    if len(data) != size:
        os._exit(SUPERVISOR)
    threading.Thread(target=watch_host, daemon=True).start()
    threading.Thread(target=watch_memory, args=(memory,), daemon=True).start()
    os.mkdir("/tmp/project")
    with tarfile.open(fileobj=io.BytesIO(data)) as project:
        project.extractall("/tmp/project", filter="data")
    # No new privileges (38). Not dumpable (4), so the tests cannot attach to this supervisor.
    prctl = ctypes.CDLL(None).prctl
    if prctl(38, 1, 0, 0, 0) or prctl(4, 0, 0, 0, 0):
        os._exit(SUPERVISOR)
    child = subprocess.Popen(
        sys.argv[4:], cwd="/tmp/project", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_AS, (memory, memory)),
        env={"PATH": os.environ["PATH"], "HOME": "/tmp", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"})
    sent = 0
    while chunk := child.stdout.read1(65536):
        sys.stdout.buffer.write(chunk[:output_limit - sent])
        sys.stdout.buffer.flush()
        sent += len(chunk)
        if sent > output_limit:
            os._exit(OUTPUT)
    os._exit({0: PASSED, 1: FAILED}.get(child.wait(), BROKEN))


main()
