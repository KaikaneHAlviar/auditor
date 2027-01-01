"""GitHub access as a GitHub App. Every token is limited to one repository and cannot merge or push."""

import base64
import json
from pathlib import Path
import shutil
import subprocess
import time
import urllib.error
import urllib.request

from .changes import NO_WINDOW

API = "https://api.github.com"
# Merging and pushing need contents: write. It is never requested, even if the App was given more.
PERMISSIONS = {"contents": "read", "pull_requests": "write", "checks": "read"}
MARK = "<!-- auditor -->"


class GitHubError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def openssl():
    """Git for Windows ships OpenSSL, but does not put it on the PATH."""
    if found := shutil.which("openssl"):
        return found
    for parent in Path(shutil.which("git") or "").parents:
        for place in ("mingw64/bin/openssl.exe", "usr/bin/openssl.exe"):
            if (parent / place).is_file():
                return str(parent / place)
    raise GitHubError("OpenSSL was not found. It comes with Git for Windows.")


def app_jwt(app_id, key):
    if not Path(key).is_file():
        raise GitHubError(f"no private key at {key}")
    now = int(time.time())
    head = b64(b'{"alg":"RS256","typ":"JWT"}')
    body = b64(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}).encode())
    done = subprocess.run([openssl(), "dgst", "-sha256", "-sign", str(key)], input=f"{head}.{body}".encode(),
                          capture_output=True, creationflags=NO_WINDOW)
    if done.returncode:
        raise GitHubError("OpenSSL could not sign with the private key")
    return f"{head}.{body}.{b64(done.stdout)}"


def call(method, path, token, body=None, api=API):
    request = urllib.request.Request(api + path, None if body is None else json.dumps(body).encode(), method=method,
                                     headers={"Authorization": f"Bearer {token}", "User-Agent": "auditor",
                                              "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=30) as reply:
                return json.load(reply)
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:400]
            if error.code < 500 or method != "GET" or attempt == 3:
                raise GitHubError(f"{method} {path}: HTTP {error.code} {detail}", error.code) from None
        except OSError as error:
            # Repeating a lost POST could post a review twice, so only reads are repeated.
            if method != "GET" or attempt == 3:
                raise GitHubError(f"{method} {path}: {error}") from None
        time.sleep(2 ** attempt)


class GitHub:
    def __init__(self, repo, app_id, key, api=API):
        self.repo, self.app_id, self.key, self.api = repo, app_id, key, api
        self._token, self._until = None, 0

    def connect(self):
        jwt = app_jwt(self.app_id, self.key)
        self.login = call("GET", "/app", jwt, api=self.api)["slug"] + "[bot]"
        self.installation = call("GET", f"/repos/{self.repo}/installation", jwt, api=self.api)["id"]
        self.token()
        return self

    def token(self):
        """Tokens last an hour and a review can wait for CI, so renew early."""
        if time.time() > self._until:
            reply = call("POST", f"/app/installations/{self.installation}/access_tokens", app_jwt(self.app_id, self.key),
                         {"repositories": [self.repo.split("/")[1]], "permissions": PERMISSIONS}, self.api)
            if reply.get("permissions", {}).get("contents") != "read":
                raise GitHubError("GitHub returned a token that could write to the repository. Refusing to use it.")
            self._token, self._until = reply["token"], time.time() + 45 * 60
        return self._token

    def _call(self, method, path, body=None):
        return call(method, f"/repos/{self.repo}{path}", self.token(), body, self.api)

    def _all(self, path, key=None):
        found = []
        for page in range(1, 31):
            reply = self._call("GET", f"{path}?per_page=100&page={page}")
            items = reply[key] if key else reply
            found += items
            if len(items) < 100:
                return found
        raise GitHubError(f"{path} has too many pages")

    def pull(self, number):
        return self._call("GET", f"/pulls/{number}")

    def own_reviews(self, number):
        return [r for r in self._all(f"/pulls/{number}/reviews")
                if (r.get("user") or {}).get("login") == self.login and MARK in (r.get("body") or "")]

    def checks(self, sha):
        runs = self._all(f"/commits/{sha}/check-runs", "check_runs")
        if not runs:
            return "none", []
        if bad := [r["name"] for r in runs if r["status"] == "completed"
                   and r["conclusion"] not in ("success", "neutral", "skipped")]:
            return "failed", bad
        if waiting := [r["name"] for r in runs if r["status"] != "completed"]:
            return "pending", waiting
        return "passed", []

    def post(self, number, sha, event, body, comments):
        review = {"commit_id": sha, "event": event, "body": body, "comments": comments}
        try:
            return self._call("POST", f"/pulls/{number}/reviews", review)
        except GitHubError as error:
            if error.status != 422 or not comments:
                raise
            # GitHub rejects the whole review if it dislikes one line number. Keep the findings in the body.
            extra = "\n\n".join(f"**`{c['path']}` line {c['line']}**\n\n{c['body']}" for c in comments)
            return self._call("POST", f"/pulls/{number}/reviews", review | {"body": f"{body}\n\n{extra}", "comments": []})

    def git_env(self):
        """Credentials for one git command. Clears the owner's own credential helper, so it is never used."""
        login = base64.b64encode(f"x-access-token:{self.token()}".encode()).decode()
        pairs = [("credential.helper", ""), ("http.https://github.com/.extraheader", f"Authorization: Basic {login}")]
        env = {"GIT_CONFIG_COUNT": str(len(pairs))}
        for n, (name, value) in enumerate(pairs):
            env |= {f"GIT_CONFIG_KEY_{n}": name, f"GIT_CONFIG_VALUE_{n}": value}
        return env
