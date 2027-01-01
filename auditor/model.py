"""Start llama-server for one review, ask for structured answers, and stop it so that the GPU is free again."""

import ctypes
from hashlib import sha256
import json
import os
import re
import secrets
import socket
import subprocess
import time
import urllib.error
import urllib.request

from .changes import NO_WINDOW
from .config import expand


class ModelError(Exception):
    pass


class NoAnswer(ModelError):
    """The server works but this answer is unusable."""


def kill_with_us(process):
    """Put the server in a job object, so that Windows ends it even if the auditor is killed."""
    if os.name != "nt":
        return None
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("flags", wintypes.DWORD), ("c", ctypes.c_size_t),
                    ("d", ctypes.c_size_t), ("e", wintypes.DWORD), ("f", ctypes.c_size_t), ("g", wintypes.DWORD),
                    ("h", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("p", ctypes.c_size_t * 4)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    limits = Extended()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            or not kernel.AssignProcessToJobObject(job, int(process._handle))):
        process.kill()
        raise ModelError("could not tie the model server to this process")
    return job  # The handle closes when this process ends.


def free_mib(server):
    done = subprocess.run([str(server), "--list-devices"], capture_output=True, text=True, errors="replace",
                          stdin=subprocess.DEVNULL, timeout=60, creationflags=NO_WINDOW)
    found = [int(n) for n in re.findall(r"(\d+) MiB free", done.stdout + done.stderr)]
    return max(found, default=None)


class LocalModel:
    def __init__(self, settings, log=None):
        self.settings, self.log = settings, log
        self.server, self.gguf = expand(settings.server), expand(settings.gguf)
        self.process = self.job = self.log_file = None
        self.calls = []

    def check_files(self):
        for path in (self.server, self.gguf):
            if not path.is_file():
                raise ModelError(f"{path} does not exist")

    def fingerprint(self):
        """Identify the weights and every setting that can change an answer. Calibration is tied to this."""
        self.check_files()
        found = sha256()
        with open(self.gguf, "rb") as weights:
            found.update(weights.read(64 * 1024 * 1024))
        s = self.settings
        found.update(json.dumps([self.gguf.name, self.gguf.stat().st_size, s.context, s.max_tokens, s.thinking,
                                 list(s.args), s.sampling], sort_keys=True).encode())
        return found.hexdigest()[:16]

    def __enter__(self):
        self.check_files()
        s = self.settings
        deadline = time.monotonic() + s.gpu_wait_minutes * 60
        while s.min_free_mib:
            free = free_mib(self.server)
            if free is not None and free >= s.min_free_mib:
                break
            if time.monotonic() > deadline:
                raise ModelError(f"the GPU has {free} MiB free and the model needs {s.min_free_mib}")
            time.sleep(30)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.key = secrets.token_hex(16)
        command = [str(self.server), "--model", str(self.gguf), "--host", "127.0.0.1", "--port", str(self.port),
                   "--ctx-size", str(s.context), "--parallel", "1", "--jinja", "--no-ui", "--offline",
                   "--reasoning", "on" if s.thinking else "off", *s.args]
        self.log_file = open(self.log, "wb") if self.log else subprocess.DEVNULL
        # The key goes through the environment because other programs can read command lines.
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=self.log_file,
                                        stderr=subprocess.STDOUT, env={**os.environ, "LLAMA_API_KEY": self.key},
                                        creationflags=NO_WINDOW)
        try:
            self.job = kill_with_us(self.process)
            deadline = time.monotonic() + s.load_minutes * 60
            while True:
                if self.process.poll() is not None:
                    raise ModelError(f"the model server stopped while loading. See {self.log}")
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=5) as reply:
                        if reply.status == 200:
                            return self
                except OSError:
                    pass
                if time.monotonic() > deadline:
                    raise ModelError("the model took too long to load")
                time.sleep(0.5)
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_):
        if self.process:
            self.process.kill()
            self.process.wait()
        if self.log_file not in (None, subprocess.DEVNULL):
            self.log_file.close()

    def ask(self, prompt, schema):
        """Return parsed JSON. One repeat with another seed, because an unusable answer can be bad luck."""
        for seed in (1, 2):
            try:
                return self._ask(prompt, schema, seed)
            except NoAnswer:
                if seed == 2:
                    raise

    def _ask(self, prompt, schema, seed):
        body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": self.settings.max_tokens, "seed": seed,
                "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True,
                                                                           "schema": schema}}, **self.settings.sampling}
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/v1/chat/completions", json.dumps(body).encode(),
                                         {"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"})
        record = {"prompt": prompt, "seed": seed}
        self.calls.append(record)
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=self.settings.request_minutes * 60) as reply:
                answer = json.load(reply)
        except urllib.error.HTTPError as error:
            record["error"] = error.read().decode(errors="replace")[:500]
            raise NoAnswer(f"the model server refused the request (HTTP {error.code})") from None
        except OSError as error:
            record["error"] = str(error)
            raise ModelError(f"the model server stopped answering: {error}") from None
        finally:
            record["seconds"] = round(time.monotonic() - started, 1)
        choice = answer["choices"][0]
        record.update(answer=choice["message"], finish=choice["finish_reason"], usage=answer.get("usage"))
        if choice["finish_reason"] != "stop":
            raise NoAnswer("the model ran out of output tokens")
        try:
            return json.loads(choice["message"]["content"])
        except (TypeError, ValueError):
            raise NoAnswer("the model did not return JSON") from None
