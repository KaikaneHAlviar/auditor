"""Read a change from Git and number its lines, so that every finding can be tied to real code."""

from dataclasses import dataclass, field
import os
import re
import subprocess

HUNK = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class GitError(Exception):
    pass


def git(repo, *args, env=None, binary=False, timeout=300):
    command = ["git", "-c", "core.quotepath=false", "-c", "core.autocrlf=false", "-c", "core.eol=lf",
               "-c", f"core.hooksPath={os.devnull}", "-C", str(repo), *args]
    done = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})}, creationflags=NO_WINDOW)
    if done.returncode:
        raise GitError(f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()[:400]}")
    return done.stdout if binary else done.stdout.decode("utf-8", errors="replace")


@dataclass
class FileChange:
    path: str
    lines: dict = field(default_factory=dict)  # New line number to text, for every line shown.
    text: str = ""
    changed: int = 0


def parse_diff(diff):
    """Parse by hunk line counts, so that file content that looks like a diff header stays content."""
    files, current, old_path, shown, number = {}, None, None, [], 0
    old_left = new_left = 0

    def finish():
        if current:
            current.text = "\n".join(shown)

    for line in diff.split("\n"):
        line = line.removesuffix("\r")
        if old_left > 0 or new_left > 0:
            mark, body = line[:1], line[1:]
            if mark == "\\":
                continue
            if mark == "-":
                shown.append(f"-      | {body}")
                old_left -= 1
                current.changed += 1
                continue
            shown.append(f"{'+' if mark == '+' else ' '}{number:5} | {body}")
            current.lines[number] = body
            number += 1
            new_left -= 1
            if mark == "+":
                current.changed += 1
            else:
                old_left -= 1
            continue
        if line.startswith("diff --git "):
            finish()
            current, old_path, shown = None, None, []
        elif line.startswith("--- "):
            old_path = line[4:].split("\t")[0].removeprefix("a/")
        elif line.startswith("+++ "):
            path = line[4:].split("\t")[0]
            path = old_path if path == "/dev/null" else path.removeprefix("b/")
            current = files[path] = FileChange(path)
        elif current and (match := HUNK.match(line)):
            counts = re.match(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)
            old_left, new_left = (1 if count is None else int(count) for count in counts.groups())
            number = int(match[1])
            shown.append("...")
    finish()
    return files


@dataclass
class Change:
    repo: str
    base: str
    head: str
    paths: list
    files: dict          # Path to FileChange, with the whole enclosing function as context.
    commentable: dict    # Path to the line numbers on which GitHub accepts a comment.

    @property
    def unreadable(self):
        """Binary files, mode changes and anything else without reviewable text."""
        return [path for path in self.paths if path not in self.files]

    @property
    def changed_lines(self):
        return sum(f.changed for f in self.files.values())


def read_change(repo, base, head):
    head = git(repo, "rev-parse", "--verify", f"{head}^{{commit}}").strip()
    base = git(repo, "merge-base", base, head).strip()

    def diff(*options):
        return git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color",
                   "--src-prefix=a/", "--dst-prefix=b/", *options, base, head, "--")

    paths = [p for p in diff("--name-only", "-z").split("\0") if p]
    return Change(str(repo), base, head, paths, parse_diff(diff("-U8", "-W")),
                  {path: set(f.lines) for path, f in parse_diff(diff("-U3")).items()})


def archive(repo, revision):
    return git(repo, "archive", "--format=tar", revision, binary=True)
