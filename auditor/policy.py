"""The verdict. Plain rules over recorded evidence. No model output is read here except confirmed findings."""

from dataclasses import dataclass
from fnmatch import fnmatch

APPROVE, CHANGES, OWNER = "approve", "request changes", "needs owner"
EVENTS = {APPROVE: "APPROVE", CHANGES: "REQUEST_CHANGES", OWNER: "COMMENT"}
EXIT = {APPROVE: 0, CHANGES: 10, OWNER: 20}


@dataclass
class Decision:
    verdict: str
    reasons: list


def protected(paths, patterns):
    return [p for p in paths
            if any(fnmatch(p.lower(), q.lower()) or fnmatch(p.rsplit("/", 1)[-1].lower(), q.lower()) for q in patterns)]


def some(names):
    names = list(names)
    return ", ".join(f"`{n}`" for n in names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def decide(policy, repo, change, tests, review, ci, round_number, trusted):
    """ci is (status, names). trusted is (may the model approve, why not). review is None when it was skipped."""
    blocking, owner = [], []
    if tests.status == "regressed":
        blocking.append(f"Tests: {tests.detail}.")
    elif tests.status != "ok":
        owner.append(f"Tests gave no evidence: {tests.detail}.")
    if tests.missing:
        owner.append(f"Tests that passed before no longer run: {some(tests.missing)}.")
    status, names = ci
    if status == "failed":
        blocking.append(f"GitHub checks failed: {some(names)}.")
    elif status == "pending":
        owner.append(f"GitHub checks did not finish in time: {some(names)}.")
    elif status == "none" and repo.require_ci:
        owner.append("This repository requires GitHub checks and none ran.")
    if review and review.blocking:
        blocking.append(f"The model found {len(review.blocking)} blocking defect(s) and confirmed them on a second look.")
    if review and review.unread:
        owner.append(f"Not fully reviewed: {some(dict(review.unread))}.")
    if hits := protected(change.paths, (*repo.protected, *repo.also_protected)):
        owner.append(f"Changes files that only the owner may approve: {some(hits)}.")
    if change.changed_lines > policy.max_changed_lines:
        owner.append(f"{change.changed_lines} changed lines exceed the limit of {policy.max_changed_lines}.")
    if not change.paths:
        owner.append("The pull request changes nothing.")
    if not trusted[0]:
        owner.append(f"The model may not approve: {trusted[1]}.")
    if blocking:
        if round_number > policy.max_rounds:
            return Decision(OWNER, [f"Still blocked after {policy.max_rounds} rounds of changes.", *blocking, *owner])
        return Decision(CHANGES, blocking + owner)
    if owner:
        return Decision(OWNER, owner)
    return Decision(APPROVE, [f"Tests: {tests.detail}.",
                              "GitHub checks passed." if status == "passed" else "No GitHub checks apply.",
                              "The model read the whole change and confirmed no blocking defect."])
