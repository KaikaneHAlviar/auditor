"""Run a project's tests at two commits in containers with no network and no access to host files.

The comparison matters more than the totals. A suite that already fails in the container must not block every
pull request, and a pull request must not pass by deleting the test that it breaks.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from threading import Thread
import time
from uuid import uuid4

from .changes import NO_WINDOW, archive

GUEST = Path(__file__).with_name("guest.py")
OUTCOMES = {20: "passed", 21: "failed", 22: "command error", 122: "memory limit", 123: "output limit",
            124: "timeout", 125: "supervisor error"}
OUTPUT_LIMIT = 8 * 1024 * 1024
RESULT = re.compile(r"^(\S+\.py::.+?) (PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b", re.M)
COLLECTION = re.compile(r"^ERROR (\S+\.py)(?: - .*)?$", re.M)
NAME = re.compile(r"auditor-(\d{10})-[0-9a-f]{32}")
START_GRACE = 90  # The container VM can be cold.


class SandboxError(Exception):
    pass


@dataclass
class Run:
    outcome: str
    output: str
    seconds: float
    results: dict = field(default_factory=dict)


@dataclass
class Comparison:
    status: str                  # ok, regressed, unavailable or not configured
    detail: str = ""
    new_failures: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    log: str = ""
    image: str = ""


def read_results(output):
    results = {}
    for name, outcome in RESULT.findall(output):
        if results.get(name) not in ("FAILED", "ERROR"):  # A teardown error follows a pass.
            results[name] = outcome
    for path in COLLECTION.findall(output):
        results[path] = "ERROR"
    return results


class Sandbox:
    def __init__(self, engine, image, memory_mb=4096):
        self.engine, self.memory_mb = engine, memory_mb
        done = self._call("image", "inspect", image)
        if done.returncode:
            raise SandboxError(f"{engine} has no local image called {image}")
        found = json.loads(done.stdout)
        # Pin the exact image, so that a tag moved during the run cannot change what is used.
        self.image = (found[0] if isinstance(found, list) else found)["Id"]
        self._reap()

    def _call(self, *args, timeout=60):
        try:
            return subprocess.run([self.engine, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)
        except FileNotFoundError:
            raise SandboxError(f"{self.engine} is not installed") from None
        except subprocess.TimeoutExpired:
            raise SandboxError(f"{self.engine} {args[0]} did not answer") from None

    def _listing(self):
        done = self._call("container", "ps", "-a", "--no-trunc")
        if done.returncode:
            raise SandboxError("cannot list containers")
        return done.stdout

    def _reap(self):
        """Remove containers of ours whose own deadline has passed."""
        for match in {m[0]: m for m in NAME.finditer(self._listing())}.values():
            if int(match[1]) < time.time():
                self._remove(match[0])

    def _remove(self, name):
        for _ in range(3):
            self._call("container", "rm", "-f", name)
            if name not in self._listing():
                return
        raise SandboxError(f"container {name} could not be removed")

    def run(self, tar, command, seconds):
        name = f"auditor-{int(time.time() + seconds + START_GRACE):010d}-{uuid4().hex}"
        memory = self.memory_mb << 20
        hardening = (["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory-swap",
                      f"{self.memory_mb}M"] if self.engine == "docker" else [])
        arguments = [self.engine, "run", "--rm", "-i", "--pull", "never", "--name", name, "--network", "none",
                     "--user", "65534:65534", "--tmpfs", "/tmp", "--memory", f"{self.memory_mb}M",
                     "--ulimit", "nproc=512:512", *hardening, "--entrypoint", "python", self.image, "-I", "-c",
                     GUEST.read_text(encoding="utf-8"), str(int(seconds)), str(OUTPUT_LIMIT), str(memory), *command]
        started = time.monotonic()
        process = subprocess.Popen(arguments, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   creationflags=NO_WINDOW)
        kept = {"out": bytearray(), "err": bytearray()}

        def feed():
            try:
                process.stdin.write(len(tar).to_bytes(8, "big") + tar)
                process.stdin.flush()  # Left open. Closing it tells the guest to stop.
            except OSError:
                pass

        def drain(stream, buffer):
            while chunk := stream.read1(65536):
                buffer.extend(chunk[:max(0, OUTPUT_LIMIT - len(buffer))])

        threads = [Thread(target=feed, daemon=True), Thread(target=drain, args=(process.stdout, kept["out"]), daemon=True),
                   Thread(target=drain, args=(process.stderr, kept["err"]), daemon=True)]
        for thread in threads:
            thread.start()
        try:
            try:
                outcome = OUTCOMES.get(process.wait(seconds + START_GRACE), "engine error")
            except subprocess.TimeoutExpired:
                outcome = "timeout"
        finally:
            # Ending the command line does not end a container, so remove it by name whatever happened.
            try:
                self._remove(name)
            finally:
                process.kill()
                process.wait()
        for thread in threads:
            thread.join(10)
        output = kept["out"].decode("utf-8", errors="replace")
        if outcome == "engine error":
            output += kept["err"].decode("utf-8", errors="replace")
        return Run(outcome, output, time.monotonic() - started, read_results(output))


FINISHED = ("passed", "failed")
BAD = ("FAILED", "ERROR")


def regressions(base, head):
    """Tests that fail now and did not fail before. A new failing test counts."""
    return sorted(n for n, r in head.results.items() if r in BAD and base.results.get(n) not in BAD)


def compare(base, head):
    """Judge the head run against the base run, without running anything."""
    if broken := [r.outcome for r in (head, base) if r.outcome in ("engine error", "supervisor error")]:
        return Comparison("unavailable", f"the sandbox itself failed with a {broken[0]}")
    if head.outcome not in FINISHED:
        if base.outcome in FINISHED:
            return Comparison("regressed", f"the tests finish on the base commit but end with a {head.outcome} here")
        return Comparison("unavailable", f"the tests end with a {head.outcome} on both commits")
    if base.outcome not in FINISHED:
        if head.outcome == "passed":
            return Comparison("ok", "all tests pass (the base commit could not run them)")
        return Comparison("unavailable", f"no baseline: the base commit ended with a {base.outcome}")
    if not head.results or not base.results:
        # Not pytest -v output, so only the exit code is known.
        if head.outcome == "passed":
            return Comparison("ok", "the test command passes")
        if base.outcome == "passed":
            return Comparison("regressed", "the test command passes on the base commit and fails here")
        return Comparison("unavailable", "the test command already fails on the base commit")
    new = regressions(base, head)
    missing = sorted(n for n, r in base.results.items() if r == "PASSED" and head.results.get(n, "SKIPPED") == "SKIPPED")
    passed = sum(r == "PASSED" for r in head.results.values())
    old = sum(r in BAD for r in head.results.values()) - len(new)
    detail = f"{passed} passed, {len(new)} new failures, {old} failures that the base commit also has"
    return Comparison("regressed" if new else "ok", detail, new, missing)


def check(config, repo_config, change, cache):
    """Compare both commits. Repeat new failures once, so that a flaky test does not send Claude hunting."""
    if not repo_config.image:
        return Comparison("not configured", "no sandbox image is set for this repository")
    try:
        box = Sandbox(config.engine, repo_config.image, repo_config.memory_mb)
        command, seconds = list(repo_config.test), repo_config.test_minutes * 60
        settings = json.dumps([change.base, box.image, command, seconds, repo_config.memory_mb])
        key = sha256(settings.encode()).hexdigest()[:32]
        saved = cache / f"{key}.json"
        with ThreadPoolExecutor(2) as pool:
            head_run = pool.submit(box.run, archive(change.repo, change.head), command, seconds)
            if saved.exists():
                base = Run(**json.loads(saved.read_text(encoding="utf-8")))
            else:
                base = pool.submit(box.run, archive(change.repo, change.base), command, seconds).result()
            head = head_run.result()
        if base.outcome in FINISHED and not saved.exists():
            cache.mkdir(parents=True, exist_ok=True)
            saved.write_text(json.dumps(base.__dict__ | {"output": ""}), encoding="utf-8")
        result = compare(base, head)
        if 0 < len(result.new_failures) <= 50 and "pytest" in command:
            # Same command, limited to the failures. Names come from test output and are passed without a shell.
            names = [n for n in result.new_failures if not n.startswith("-")]
            again = box.run(archive(change.repo, change.head), [*command, *names], seconds)
            if again.outcome in FINISHED:
                steady = [n for n in result.new_failures if again.results.get(n) != "PASSED"]
                if flaky := len(result.new_failures) - len(steady):
                    result.detail += f". {flaky} passed when repeated and were ignored"
                result.new_failures = steady
                result.status = "regressed" if steady else "ok"
        result.log, result.image = head.output, box.image
        return result
    except SandboxError as error:
        return Comparison("unavailable", str(error))

