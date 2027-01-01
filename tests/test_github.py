"""The whole review against a local imitation of GitHub's API. The tests and the model are replaced."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import subprocess
from threading import Thread

import pytest

from auditor import config, pipeline
from auditor.github import GitHub, GitHubError, openssl
from auditor.review import Finding, Review
from auditor.sandbox import Comparison

NAME = "owner/project"


@pytest.fixture(scope="session")
def key(tmp_path_factory):
    path = tmp_path_factory.mktemp("key") / "app.pem"
    subprocess.run([openssl(), "genrsa", "-out", str(path), "2048"], check=True, capture_output=True)
    return path


@pytest.fixture
def project(tmp_path):
    def run(*args):
        return subprocess.run(["git", "-C", tmp_path / "origin", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                              check=True, capture_output=True, text=True).stdout.strip()
    (tmp_path / "origin").mkdir()
    run("init", "-b", "main")
    (tmp_path / "origin/a.py").write_text("x = 1\n", newline="\n")
    run("add", "."), run("commit", "-m", "1"), run("checkout", "-b", "work")
    (tmp_path / "origin/a.py").write_text("x = 1\ny = 2\n", newline="\n")
    run("commit", "-am", "2")
    run("update-ref", "refs/pull/7/head", "work")
    return tmp_path / "origin", run("rev-parse", "work")


@pytest.fixture
def world(project, key, tmp_path, monkeypatch):
    origin, head = project

    class World:
        posted, requests, reviews, permissions, reject_lines = [], [], [], None, False
        runs = [{"name": "build", "status": "completed", "conclusion": "success"}]
        pull = {"state": "open", "draft": False, "title": "Add y", "body": None,
                "head": {"sha": head, "repo": {"full_name": NAME}},
                "base": {"ref": "main", "repo": {"full_name": NAME, "clone_url": str(origin)}}}
        on_pull = staticmethod(lambda: None)

    world = World()
    world.posted, world.requests, world.reviews = [], [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def handle_any(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "null")
            path = self.path.split("?")[0]
            world.requests.append((self.command, path, body))
            status, reply = 200, {}
            if path == "/app":
                reply = {"slug": "auditor"}
            elif path.endswith("/installation"):
                reply = {"id": 5}
            elif path.endswith("/access_tokens"):
                reply = {"token": "t", "permissions": world.permissions or body["permissions"]}
            elif path.endswith("/pulls/7"):
                world.on_pull()
                reply = world.pull
            elif path.endswith("/reviews") and self.command == "GET":
                reply = world.reviews
            elif path.endswith("/reviews") and world.reject_lines and body["comments"]:
                status, reply = 422, {"message": "line must be part of the diff"}
            elif path.endswith("/reviews"):
                world.posted.append(body)
                reply = {"html_url": "https://example.com/review"}
            elif path.endswith("/check-runs"):
                reply = {"check_runs": world.runs}
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = handle_any

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "HOME", tmp_path / "home")
    weights = tmp_path / "m.gguf"
    weights.write_bytes(b"w")
    settings = config.Config(config.App("1", str(key)), config.Model(str(weights), server=str(weights)),
                             config.Policy(approve="always", ci_wait_minutes=0), {NAME: config.Repo(image="x")})
    world.found, world.tests = Review(), Comparison("ok", "5 passed")
    monkeypatch.setattr(pipeline, "examine", lambda *_: (world.tests, world.found, ""))
    world.github = GitHub(NAME, "1", key, f"http://127.0.0.1:{server.server_port}")

    def audit(**options):
        world.github.connect()
        return pipeline.audit_pull(settings, world.github, NAME, 7, say=lambda _: None, **options)[0]

    world.audit, world.head = audit, head
    yield world
    server.shutdown()


def earlier(world, state, sha="old", login="auditor[bot]"):
    return {"state": state, "commit_id": sha, "user": {"login": login}, "body": "<!-- auditor --> text"}


def test_approval_is_tied_to_the_commit_and_recorded(world):
    assert world.audit() == "approve"
    assert world.posted[0]["event"] == "APPROVE" and world.posted[0]["commit_id"] == world.head
    entry = json.loads((config.HOME / "ledger.jsonl").read_text())
    assert entry["head"] == world.head and entry["verdict"] == "approve" and entry["posted"]


def test_findings_become_line_comments_that_ping_nobody(world):
    world.found = Review([Finding("a.py", 2, "blocking", "Wrong @owner", "<!-- s", "f")])
    assert world.audit() == "request changes"
    comment = world.posted[0]["comments"][0]
    assert (comment["path"], comment["line"], comment["side"]) == ("a.py", 2, "RIGHT")
    assert "@owner" not in comment["body"] and "<!--" not in comment["body"]


def test_rejected_line_comments_move_into_the_body(world):
    world.reject_lines, world.found = True, Review([Finding("a.py", 2, "blocking", "Wrong", "s", "f")])
    assert world.audit() == "request changes"
    assert len(world.posted) == 1 and "`a.py` line 2" in world.posted[0]["body"]


def test_token_is_limited_to_one_repository_and_cannot_write_code(world):
    world.audit()
    asked = next(body for _, path, body in world.requests if path.endswith("/access_tokens"))
    assert asked == {"repositories": ["project"],
                     "permissions": {"contents": "read", "pull_requests": "write", "checks": "read"}}
    assert not any("merge" in path for _, path, _ in world.requests)


def test_token_that_could_merge_is_refused(world):
    world.permissions = {"contents": "write"}
    with pytest.raises(GitHubError, match="Refusing"):
        world.audit()
    assert not world.posted


def test_push_during_the_review_posts_nothing(world):
    seen = []

    def push():
        seen.append(1)
        if len(seen) == 2:
            world.pull = world.pull | {"head": world.pull["head"] | {"sha": "f" * 40}}
    world.on_pull = push
    with pytest.raises(pipeline.CannotReview, match="changed during"):
        world.audit()
    assert not world.posted


@pytest.mark.parametrize("change", [{"state": "closed"}, {"draft": True},
                                    {"head": {"sha": "0" * 40, "repo": {"full_name": "stranger/project"}}}])
def test_closed_draft_and_fork_pulls_are_refused(world, change):
    world.pull = world.pull | change
    with pytest.raises(pipeline.CannotReview):
        world.audit()
    assert not world.posted


def test_same_commit_is_not_reviewed_twice(world):
    world.reviews = [earlier(world, "CHANGES_REQUESTED", world.head)]
    assert world.audit() == "request changes" and not world.posted
    assert world.audit(force=True) == "approve" and world.posted


def test_round_limit_counts_only_the_auditors_own_reviews(world):
    world.found = Review([Finding("a.py", 2, "blocking", "Wrong", "s", "f")])
    world.reviews = [earlier(world, "CHANGES_REQUESTED", login="owner")] * 5
    assert world.audit() == "request changes"
    world.reviews = [earlier(world, "CHANGES_REQUESTED")] * 3
    assert world.audit() == "needs owner" and world.posted[-1]["event"] == "COMMENT"


def test_failed_checks_request_changes(world):
    world.runs = [{"name": "build", "status": "completed", "conclusion": "failure"}]
    assert world.audit() == "request changes"


def test_dry_run_and_pause_post_nothing(world):
    assert world.audit(dry_run=True) == "approve"
    (config.HOME / "PAUSED").touch()
    with pytest.raises(pipeline.CannotReview, match="paused"):
        world.audit()
    assert not world.posted
