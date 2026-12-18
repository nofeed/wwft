"""Plugin packages (market packs, sources): installing and removing them from the CLI only."""

import importlib
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from importlib.metadata import version
from typing import Literal, NamedTuple

from wwft.messages import t
from wwft.packs import PackError, registrations

# A git repository with a host and a path, optionally @tag or @branch: https, git+https or git+ssh.
REPOSITORY = re.compile(
    r"(?P<scheme>https|git\+https|git\+ssh)://(?:(?!-)[^\s/@#?]+@)?[A-Za-z0-9][A-Za-z0-9.-]*(?::\d+)?"
    r"/[^\s@#?]+(?:@(?!-)[^\s@#?]+)?"
)


@dataclass(frozen=True)
class Kind:
    """One kind of plugin: its CLI command, entry-point group, official packages by id, and wording."""

    command: str
    group: str
    # Official ids -> their git repository, until 0.2 reads them from a registry.
    official: dict[str, str]
    noun: str
    enable: str  # how to switch on what an install adds


class Registered(NamedTuple):
    id: str
    package: str
    version: str


def requirement(repository: str) -> str:
    found = REPOSITORY.fullmatch(repository)
    if not found:
        how = (
            "{repository!r} is not a git repository: give https://, git+https:// or git+ssh://host/path[@ref]"
        )
        raise PackError(t("market.bad_repository", how, repository=repository))
    return f"git+{repository}" if found["scheme"] == "https" else repository


def available(kind: Kind, installed: set[str]) -> list[dict[str, str]]:
    """The official packages not installed, each with its command."""
    return [
        {"id": name, "install": f"wwft {kind.command} add {name}"}
        for name in kind.official
        if name not in installed
    ]


def _installer(action: Literal["install", "uninstall"], *targets: str) -> list[str]:
    """uv when present, else pip, always into wwft's own environment."""
    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", action, "--python", sys.executable, *targets]
    return [sys.executable, "-m", "pip", action, *(["-y"] if action == "uninstall" else []), *targets]


def registered(kind: Kind) -> set[Registered]:
    """Every entry point of the kind's group with the distribution that registers it."""
    return {Registered(entry.name, dist.name, dist.version) for dist, entry in registrations(kind.group)}


def owners(found: set[Registered], name: str, missing: str) -> set[str]:
    """The packages that register an id; PackError with `missing` when none does."""
    packages = {r.package for r in found if r.id == name}
    if not packages:
        raise PackError(missing)
    return packages


def run(command: list[str]) -> int:
    return subprocess.run(command, check=False).returncode


def add(kind: Kind, target: str) -> tuple[int, list[str]]:
    """Install by official id or git repository: exit code, ids registered anew; wwft stays put."""
    before = registered(kind)
    code = run(
        _installer("install", requirement(kind.official.get(target, target)), f"wwft=={version('wwft')}")
    )
    importlib.invalidate_caches()
    return code, sorted({found.id for found in registered(kind) - before})


def uninstall(packages: set[str]) -> int:
    return run(_installer("uninstall", *sorted(packages)))
