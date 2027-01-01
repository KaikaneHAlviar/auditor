"""Settings live outside every reviewed repository, so a pull request cannot change how it is judged."""

from dataclasses import dataclass, field
import os
from pathlib import Path
import tomllib

HOME = Path(os.environ.get("AUDITOR_HOME") or Path.home() / ".auditor")

# An approval from a model is never enough for these. Patterns match the whole path or the file name.
PROTECTED = (".github/*", ".claude/*", "CLAUDE.md", "AGENTS.md", ".gitattributes", ".gitmodules",
             "requirements*.txt", "pyproject.toml", "*.lock", "package.json", "package-lock.json",
             "Dockerfile*", "Containerfile*")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class App:
    app_id: str = ""
    private_key: str = ""


@dataclass(frozen=True)
class Model:
    gguf: str
    server: str = "~/.unsloth/llama.cpp/build/bin/Release/llama-server.exe"
    context: int = 16384
    max_tokens: int = 2048
    thinking: bool = False
    args: tuple = ()
    sampling: dict = field(default_factory=lambda: {"temperature": 0})
    min_free_mib: int = 0       # Wait for this much free GPU memory before loading.
    gpu_wait_minutes: float = 30
    load_minutes: float = 10
    request_minutes: float = 15


@dataclass(frozen=True)
class Policy:
    approve: str = "calibrated"  # calibrated, always or never
    min_bugs_caught: float = 0.8
    max_good_blocked: float = 0.2
    max_rounds: int = 3
    max_changed_lines: int = 1500
    ci_wait_minutes: float = 45


@dataclass(frozen=True)
class Repo:
    image: str = ""              # A local container image that holds the project's dependencies.
    test: tuple = ("python", "-m", "pytest", "-v", "--tb=short", "-p", "no:cacheprovider")
    test_minutes: float = 10
    memory_mb: int = 4096
    require_ci: bool = False
    protected: tuple = PROTECTED
    also_protected: tuple = ()


@dataclass(frozen=True)
class Config:
    app: App
    model: Model
    policy: Policy
    repos: dict
    engine: str = "wslc"


def build(kind, values, where):
    known = kind.__dataclass_fields__
    if unknown := set(values) - set(known):
        raise ConfigError(f"[{where}] has unknown settings: {', '.join(sorted(unknown))}")
    values = {k: tuple(v) if isinstance(v, list) else v for k, v in values.items()}
    try:
        return kind(**values)
    except TypeError as error:
        raise ConfigError(f"[{where}] {error}") from None


def parse(data):
    if unknown := set(data) - {"app", "model", "policy", "repos", "sandbox"}:
        raise ConfigError(f"unknown sections: {', '.join(sorted(unknown))}")
    policy = build(Policy, data.get("policy", {}), "policy")
    if policy.approve not in ("calibrated", "always", "never"):
        raise ConfigError("[policy] approve must be calibrated, always or never")
    engine = data.get("sandbox", {}).get("engine", "wslc")
    if engine not in ("wslc", "docker"):
        raise ConfigError("[sandbox] engine must be wslc or docker")
    return Config(build(App, data.get("app", {}), "app"), build(Model, data.get("model", {}), "model"), policy,
                  {name.lower(): build(Repo, values, f"repos.{name}") for name, values in data.get("repos", {}).items()},
                  engine)


def load(path=None):
    path = Path(path) if path else HOME / "config.toml"
    try:
        return parse(tomllib.loads(path.read_text(encoding="utf-8-sig")))
    except FileNotFoundError:
        raise ConfigError(f"no config at {path}. Copy one from examples/.") from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from None


def expand(path):
    return Path(os.path.expandvars(path)).expanduser()
