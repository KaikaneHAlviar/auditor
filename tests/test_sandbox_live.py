"""Containment checks with a real engine. Set AUDITOR_TEST_IMAGE to a local image that has pytest."""

import io
import os
import tarfile

import pytest

from auditor.sandbox import Sandbox

IMAGE = os.environ.get("AUDITOR_TEST_IMAGE")
pytestmark = pytest.mark.skipif(not IMAGE, reason="AUDITOR_TEST_IMAGE is not set")


@pytest.fixture(scope="module")
def box():
    return Sandbox(os.environ.get("AUDITOR_TEST_ENGINE", "wslc"), IMAGE, 512)


def python(box, code, seconds=20):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        entry = tarfile.TarInfo("main.py")
        entry.size = len(code.encode())
        tar.addfile(entry, io.BytesIO(code.encode()))
    return box.run(data.getvalue(), ["python", "main.py"], seconds)


def test_no_network(box):
    code = ("import socket\nfor host in ('1.1.1.1', 'host.wslc.internal', 'host.docker.internal'):\n"
            "    try:\n        socket.create_connection((host, 443), 2)\n        print('REACHED', host)\n"
            "    except OSError:\n        print('blocked')\n")
    run = python(box, code)
    assert run.outcome == "passed" and run.output.count("blocked") == 3


def test_no_host_files_secrets_or_privileges(box):
    code = ("import os\nprint(os.getuid(), sorted(os.environ), os.path.exists('/mnt/c'))\n"
            "print([l for l in open('/proc/self/status') if l.startswith(('CapEff', 'NoNewPrivs'))])\n")
    output = python(box, code).output
    assert output.startswith("65534 ['HOME', 'LANG', 'PATH', 'PYTHONDONTWRITEBYTECODE'] False")
    assert "0000000000000000" in output and "NoNewPrivs:\\t1" in output


def test_deadline_and_memory_are_enforced_and_nothing_is_left(box):
    assert python(box, "import time\ntime.sleep(60)", 3).outcome == "timeout"
    hungry = "import subprocess, sys\n[subprocess.Popen([sys.executable, '-c', " \
             "'b = bytearray(200 << 20); import time; time.sleep(30)']) for _ in range(5)]\nimport time\ntime.sleep(20)"
    assert python(box, hungry, 25).outcome in ("memory limit", "engine error")
    assert "auditor-" not in box._listing()


def test_exit_codes(box):
    assert python(box, "raise SystemExit(1)").outcome == "failed"
    assert python(box, "raise SystemExit(5)").outcome == "command error"
