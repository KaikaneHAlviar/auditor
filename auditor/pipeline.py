"""One review from start to finish: tests, model, GitHub checks, verdict, post, record."""

from contextlib import contextmanager
import ctypes
import json
import os
import time

from . import config
from .calibrate import trusted
from .changes import git, read_change
from .github import MARK
from .model import LocalModel, ModelError
from .policy import APPROVE, CHANGES, EVENTS, OWNER, decide
from .review import PROMPTS, Review, review
from .sandbox import check

STATES = {"APPROVED": APPROVE, "CHANGES_REQUESTED": CHANGES, "DISMISSED": CHANGES, "COMMENTED": OWNER}


class CannotReview(Exception):
    """Nothing was decided and nothing was posted."""


@contextmanager
def only_one(wait_minutes=120, say=print):
    """One review at a time, so that two never load a model together. Windows drops the lock if we die."""
    import msvcrt
    config.HOME.mkdir(parents=True, exist_ok=True)
    with open(config.HOME / "lock", "a+b") as lock:
        deadline, told = time.monotonic() + wait_minutes * 60, False
        while True:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise CannotReview("another review is still running") from None
                if not told:
                    say("waiting for another review to finish")
                    told = True
                time.sleep(2)
        if os.name == "nt":
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)  # Stay awake. The display may sleep.
        try:
            yield
        finally:
            if os.name == "nt":
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def quiet(text):
    """Model text must not notify people or hide content on GitHub."""
    return text.replace("@", "@\u200b").replace("<", "&lt;")


def comment(finding):
    label = "Blocking" if finding.severity == "blocking" else "Advisory"
    return f"**{label}: {quiet(finding.title)}**\n\n{quiet(finding.scenario)}\n\n**Suggested fix:** {quiet(finding.fix)}"


def render(decision, change, tests, found, ci, round_number, policy, model_name, standing, skipped):
    heads = {APPROVE: "Approved", CHANGES: "Changes requested", OWNER: "Needs the owner"}
    lines = [MARK, f"## {heads[decision.verdict]}", "", *(f"- {reason}" for reason in decision.reasons)]
    if tests.new_failures:
        lines += ["", "**New test failures**", "", *(f"- `{name}`" for name in tests.new_failures[:20])]
        if len(tests.new_failures) > 20:
            lines.append(f"- and {len(tests.new_failures) - 20} more")
    if skipped:
        lines += ["", f"The model review was skipped: {skipped}."]
    elif found.findings:
        lines += ["", f"The model left {len(found.findings)} comment(s). It is advisory and can be wrong. "
                      "If a finding is mistaken, reply with the reason instead of changing correct code."]
    lines += ["", "<details><summary>Evidence</summary>", "", "| | |", "| --- | --- |",
              f"| Commit | `{change.head}` against `{change.base[:12]}` |",
              f"| Round | {round_number} of {policy.max_rounds} |", f"| Tests | {tests.status}: {tests.detail} |",
              f"| Image | `{tests.image[:19] or 'none'}` |", f"| GitHub checks | {ci[0]} |",
              f"| Model | {model_name}, {standing} |", "", "</details>", "",
              "Automated review by a local model. It cannot merge."]
    return "\n".join(lines)


def split_comments(change, found):
    """GitHub accepts comments only on lines inside its own diff. The rest go into the body."""
    inline, other = [], []
    for f in found.findings:
        if f.line in change.commentable.get(f.path, ()):
            inline.append({"path": f.path, "line": f.line, "side": "RIGHT", "body": comment(f)})
        else:
            other.append(f"**`{f.path}` line {f.line}**\n\n{comment(f)}")
    return inline, other


def examine(settings, repo_settings, change, title, description, folder, say=print):
    """Everything that needs no GitHub access. Returns (tests, review, why the model was skipped)."""
    say(f"{len(change.paths)} files, {change.changed_lines} changed lines. Running tests on both commits")
    started = time.monotonic()
    tests = check(settings, repo_settings, change, config.HOME / "baselines")
    (folder / "tests.log").write_text(tests.log, encoding="utf-8")
    say(f"tests: {tests.status}, {tests.detail} ({time.monotonic() - started:.0f} s)")
    if tests.status == "regressed":
        return tests, Review(), "the tests must pass first"
    if change.changed_lines > settings.policy.max_changed_lines:
        return tests, Review(), "the change is over the size limit"
    started = time.monotonic()
    model = LocalModel(settings.model, folder / "server.log")
    try:
        with model:
            say(f"model loaded in {time.monotonic() - started:.0f} s")
            found = review(model, change, title, description, settings.model)
    except ModelError as error:
        raise CannotReview(str(error)) from None
    finally:
        (folder / "model.json").write_text(json.dumps(model.calls, indent=1), encoding="utf-8")
    (folder / "discarded.json").write_text(json.dumps(found.discarded, indent=1), encoding="utf-8")
    say(f"model: {len(found.blocking)} blocking, {len(found.findings) - len(found.blocking)} advisory, "
        f"{len(found.discarded)} discarded ({time.monotonic() - started:.0f} s)")
    return tests, found, ""


def record(entry):
    with open(config.HOME / "ledger.jsonl", "a", encoding="utf-8") as ledger:
        ledger.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **entry}) + "\n")


def run_folder(name):
    folder = config.HOME / "runs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}"
    folder.mkdir(parents=True)
    return folder


def refuse_if_paused():
    if (config.HOME / "PAUSED").exists():
        raise CannotReview("the auditor is paused. The owner can run `auditor resume`")


def audit_local(settings, repo_settings, path, base, head, title, description, say=print):
    """Review two commits in a local checkout. Posts nothing."""
    refuse_if_paused()
    with only_one(say=say):
        change = read_change(path, base, head)
        folder = run_folder("local")
        tests, found, skipped = examine(settings, repo_settings, change, title, description, folder, say)
        model = LocalModel(settings.model)
        standing = trusted(settings.policy, model)
        decision = decide(settings.policy, repo_settings, change, tests, None if skipped else found, ("none", []), 1, standing)
        inline, other = split_comments(change, found)
        text = render(decision, change, tests, found, ("not read", []), 1, settings.policy, model.gguf.name, standing[1], skipped)
        text += "".join(f"\n\n**`{c['path']}` line {c['line']}**\n\n{c['body']}" for c in inline)
        text += "".join(f"\n\n{part}" for part in other)
        (folder / "review.md").write_text(text, encoding="utf-8")
        record({"target": str(path), "head": change.head, "verdict": decision.verdict, "reasons": decision.reasons,
                "posted": False, "run": folder.name})
        return decision, text, folder


def wait_for_checks(github, sha, minutes, say=print, pause=30):
    deadline, told = time.monotonic() + minutes * 60, False
    while True:
        ci = github.checks(sha)
        if ci[0] != "pending" or time.monotonic() > deadline:
            return ci
        if not told:
            say("waiting for GitHub checks")
            told = True
        time.sleep(pause)


def refuse_pull(pull):
    if pull["state"] != "open":
        return "the pull request is not open"
    if pull.get("draft"):
        return "the pull request is a draft"
    if ((pull["head"].get("repo") or {}).get("full_name") or "").lower() != pull["base"]["repo"]["full_name"].lower():
        return "the pull request comes from a fork"
    return ""


def audit_pull(settings, github, name, number, force=False, dry_run=False, say=print):
    """Review a pull request and post the verdict."""
    refuse_if_paused()
    repo_settings = settings.repos[name.lower()]
    with only_one(say=say):
        pull = github.pull(number)
        if why := refuse_pull(pull):
            raise CannotReview(why)
        head = pull["head"]["sha"]
        earlier = github.own_reviews(number)
        done = [r for r in earlier if r["commit_id"] == head]
        if done and not force:
            verdict = STATES.get(done[-1]["state"], OWNER)
            return verdict, f"Commit {head[:12]} was already reviewed: {verdict}.\n\n{done[-1]['body']}"
        round_number = 1 + sum(r["state"] in ("CHANGES_REQUESTED", "DISMISSED") for r in earlier)

        mirror = config.HOME / "repos" / (name.lower().replace("/", "__") + ".git")
        if not mirror.exists():
            mirror.parent.mkdir(parents=True, exist_ok=True)
            git(mirror.parent, "init", "--quiet", "--bare", str(mirror))
        git(mirror, "fetch", "--quiet", "--no-tags", pull["base"]["repo"]["clone_url"],
            f"+refs/heads/{pull['base']['ref']}:refs/auditor/base", f"+refs/pull/{number}/head:refs/auditor/head",
            env=github.git_env())
        change = read_change(mirror, "refs/auditor/base", head)

        folder = run_folder(f"{name.split('/')[1]}-{number}")
        tests, found, skipped = examine(settings, repo_settings, change, pull["title"], pull.get("body") or "", folder, say)
        # No point in waiting for checks when the answer is already no.
        blocked = tests.status == "regressed" or found.blocking
        ci = wait_for_checks(github, head, 0 if blocked else settings.policy.ci_wait_minutes, say)
        model = LocalModel(settings.model)
        standing = trusted(settings.policy, model)
        decision = decide(settings.policy, repo_settings, change, tests, None if skipped else found, ci, round_number, standing)
        text = render(decision, change, tests, found, ci, round_number, settings.policy, model.gguf.name, standing[1], skipped)
        inline, other = split_comments(change, found)
        text = "\n\n".join([text, *other])
        shown = text + "".join(f"\n\n**`{c['path']}` line {c['line']}**\n\n{c['body']}" for c in inline)
        (folder / "review.md").write_text(shown, encoding="utf-8")

        refuse_if_paused()
        now = github.pull(number)
        if now["head"]["sha"] != head or now["base"]["ref"] != pull["base"]["ref"] or refuse_pull(now):
            raise CannotReview("the pull request changed during the review, so nothing was posted. Run it again")
        posted = None
        if not dry_run:
            posted = github.post(number, head, EVENTS[decision.verdict], text, inline).get("html_url")
        record({"target": f"{name}#{number}", "head": head, "base": change.base, "round": round_number,
                "verdict": decision.verdict, "reasons": decision.reasons, "posted": posted, "image": tests.image,
                "model": model.fingerprint(), "prompts": PROMPTS, "run": folder.name})
        return decision.verdict, shown
