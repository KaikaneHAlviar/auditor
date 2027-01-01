"""Command line. Exit codes tell the calling agent what to do next."""

import argparse
import re
import sys
import time

from . import calibrate, config
from .changes import GitError
from .github import GitHub, GitHubError
from .model import LocalModel, ModelError, free_mib
from .pipeline import CannotReview, audit_local, audit_pull, only_one
from .policy import EXIT
from .sandbox import Sandbox, SandboxError

CANNOT = 30


def say(text):
    print(f"[{time.strftime('%H:%M:%S')}] {text}", file=sys.stderr, flush=True)


def doctor(settings):
    """Check every part without reviewing anything."""
    bad = 0

    def part(name, test):
        nonlocal bad
        try:
            print(f"ok    {name}: {test()}")
        except (GitHubError, ModelError, SandboxError, config.ConfigError, OSError) as error:
            bad += 1
            print(f"FAIL  {name}: {error}")

    def model():
        found = LocalModel(settings.model)
        found.check_files()
        return f"{found.gguf.name}, {free_mib(found.server)} MiB of GPU memory free, {settings.model.min_free_mib} needed"

    def approval():
        allowed, why = calibrate.trusted(settings.policy, LocalModel(settings.model))
        return f"{'the model may approve' if allowed else 'the model may NOT approve'} ({why})"

    part("model", model)
    part("approval", approval)
    for name, repo in settings.repos.items():
        part(f"sandbox for {name}", lambda: Sandbox(settings.engine, repo.image, repo.memory_mb).image[:19]
             if repo.image else "no image set, so nothing can be approved")
        part(f"GitHub access to {name}", lambda: "signed in as " + GitHub(
            name, settings.app.app_id, config.expand(settings.app.private_key)).connect().login)
    return CANNOT if bad else 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="auditor", description=__doc__,
                                     epilog="Exit codes: 0 approved, 10 changes requested, 20 needs the owner, "
                                            "30 could not review.")
    parser.add_argument("--config", help="default: ~/.auditor/config.toml")
    commands = parser.add_subparsers(dest="command", required=True)
    pull = commands.add_parser("review", help="review a pull request and post the verdict")
    pull.add_argument("pull", help="owner/repository#number")
    pull.add_argument("--dry-run", action="store_true", help="do everything except post")
    pull.add_argument("--force", action="store_true", help="review a commit again")
    local = commands.add_parser("local", help="review two commits in a local checkout, without GitHub")
    local.add_argument("path")
    local.add_argument("base")
    local.add_argument("head")
    local.add_argument("--repo", help="use the settings of this configured repository")
    local.add_argument("--title", default="")
    local.add_argument("--description", default="")
    commands.add_parser("calibrate", help="measure the model on labelled changes")
    commands.add_parser("doctor", help="check the setup")
    commands.add_parser("pause", help="stop all reviews until resumed")
    commands.add_parser("resume")
    args = parser.parse_args(argv)
    marker = config.HOME / "PAUSED"
    try:
        if args.command == "pause":
            config.HOME.mkdir(parents=True, exist_ok=True)
            marker.touch()
            return 0
        if args.command == "resume":
            marker.unlink(missing_ok=True)
            return 0
        settings = config.load(args.config)
        if args.command == "doctor":
            return doctor(settings)
        if args.command == "calibrate":
            with only_one(say=say):
                print(calibrate.run(settings.model, say))
            print(calibrate.trusted(settings.policy, LocalModel(settings.model))[1])
            return 0
        if args.command == "local":
            repo = settings.repos.get(args.repo.lower()) if args.repo else config.Repo()
            if repo is None:
                raise config.ConfigError(f"{args.repo} is not in the config")
            decision, text, folder = audit_local(settings, repo, args.path, args.base, args.head,
                                                 args.title, args.description, say)
            print(text)
            say(f"run folder: {folder}")
            return EXIT[decision.verdict]
        match = re.fullmatch(r"([\w.-]+/[\w.-]+)#(\d+)", args.pull)
        if not match:
            raise config.ConfigError("give the pull request as owner/repository#number")
        name, number = match[1], int(match[2])
        if name.lower() not in settings.repos:
            raise config.ConfigError(f"{name} is not in the config, so it may not be reviewed")
        github = GitHub(name, settings.app.app_id, config.expand(settings.app.private_key)).connect()
        verdict, text = audit_pull(settings, github, name, number, args.force, args.dry_run, say)
        print(text)
        return EXIT[verdict]
    except (CannotReview, GitError, GitHubError, ModelError, SandboxError, config.ConfigError) as error:
        print(f"Could not review: {error}", file=sys.stderr)
        return CANNOT


if __name__ == "__main__":
    sys.exit(main())
