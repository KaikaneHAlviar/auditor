"""Measure this exact model and configuration on labelled changes before it may approve anything."""

from difflib import unified_diff
import json
from math import sqrt
from pathlib import Path
import time
import tomllib

from . import config
from .changes import Change, parse_diff
from .model import LocalModel
from .review import PROMPTS, review

CASES = Path(__file__).with_name("cases.toml")


def load_cases():
    found = []
    for case in tomllib.loads(CASES.read_text(encoding="utf-8"))["case"]:
        for label in ("good", "bug"):
            path = case["path"]
            diff = f"diff --git a/{path} b/{path}\n" + "".join(unified_diff(
                case["before"].splitlines(True), case[label].splitlines(True), f"a/{path}", f"b/{path}", n=50))
            files = parse_diff(diff)
            found.append((case, label, Change("", "", "", [path], files, {path: set(files[path].lines)})))
    return found


def interval(hits, total):
    """95% Wilson interval. With this few cases it is wide, and the report should show that."""
    z, p = 1.96, hits / total
    middle, spread = p + z * z / (2 * total), z * sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    return [round((middle + sign * spread) / (1 + z * z / total), 2) for sign in (-1, 1)]


def key(model):
    return f"{model.fingerprint()}-{PROMPTS}"


def records():
    path = config.HOME / "calibration.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def trusted(policy, model):
    """May this model approve? Returns (answer, reason)."""
    if policy.approve != "calibrated":
        return policy.approve == "always", f"approve is set to {policy.approve}"
    record = records().get(key(model))
    if not record:
        return False, "this model and configuration has not been calibrated. Run `auditor calibrate`"
    caught, blocked = record["bugs_caught"] / record["bugs"], record["good_blocked"] / record["good"]
    summary = f"calibration caught {caught:.0%} of defects and blocked {blocked:.0%} of correct changes"
    return caught >= policy.min_bugs_caught and blocked <= policy.max_good_blocked, summary


def run(settings, say=print):
    rows, started = [], time.monotonic()
    folder = config.HOME / "calibration"
    folder.mkdir(parents=True, exist_ok=True)
    with LocalModel(settings, folder / "server.log") as model:
        say(f"model loaded in {time.monotonic() - started:.0f} s")
        for case, label, change in load_cases():
            begun = time.monotonic()
            result = review(model, change, case["title"], case["description"], settings)
            blocked = bool(result.blocking or result.unread)
            rows.append({"case": case["name"], "label": label, "blocked": blocked, "unread": result.unread,
                         "findings": [f.__dict__ for f in result.findings], "discarded": result.discarded,
                         "seconds": round(time.monotonic() - begun, 1)})
            say(f"{'ok   ' if blocked == (label == 'bug') else 'WRONG'} {case['name']}/{label}: "
                f"{'blocked' if blocked else 'passed'} in {rows[-1]['seconds']} s")
        identity = key(model)
    (folder / f"{identity}.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    bugs, good = ([r["blocked"] for r in rows if r["label"] == label] for label in ("bug", "good"))
    record = {"model": model.gguf.name, "date": time.strftime("%Y-%m-%d"), "bugs": len(bugs), "bugs_caught": sum(bugs),
              "bugs_interval": interval(sum(bugs), len(bugs)), "good": len(good), "good_blocked": sum(good),
              "good_interval": interval(sum(good), len(good)), "median_seconds": sorted(r["seconds"] for r in rows)[len(rows) // 2]}
    (config.HOME / "calibration.json").write_text(json.dumps(records() | {identity: record}, indent=1), encoding="utf-8")
    return record
