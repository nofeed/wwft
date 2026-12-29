"""Plugin packages (market packs, sources): installing and removing them from the CLI only."""

import importlib
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any, Literal, NamedTuple
from urllib.parse import parse_qsl, urlsplit

from packaging.utils import canonicalize_name

from wwft.messages import t
from wwft.packs import PackError, registrations

# A git repository with a host and a path, optionally @tag or @branch: https, git+https or git+ssh.
REPOSITORY = re.compile(
    r"(?P<base>(?P<scheme>https|git\+https|git\+ssh)://(?:(?!-)[^\s/@#?]+@)?[A-Za-z0-9][A-Za-z0-9.-]*"
    r"(?::\d+)?/[^\s@#?]+)(?:@(?!-)[^\s@#?]+)?"
)
# uv writes it at the root of every `uv tool install` environment; it is all `uv tool upgrade` reinstalls.
RECEIPT = Path(sys.prefix, "uv-receipt.toml")
REQUIREMENT_KEYS = {
    "name",
    "extras",
    "marker",
    "specifier",
    "git",
    "url",
    "subdirectory",
    "path",
    "directory",
}
GIT_REFS = {"rev", "tag", "branch"}
GIT_FRAGMENT = ("subdirectory", "lfs")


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


def requirement(repository: str) -> tuple[str, str]:
    """What uv or pip installs for a git repository, and the same without its @ref."""
    found = REPOSITORY.fullmatch(repository)
    if not found:
        how = (
            "{repository!r} is not a git repository: give https://, git+https:// or git+ssh://host/path[@ref]"
        )
        raise PackError(t("market.bad_repository", how, repository=repository))
    prefix = "git+" if found["scheme"] == "https" else ""
    return prefix + repository, prefix + found["base"]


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
    return subprocess.run(command, check=False).returncode  # noqa: S603 - an argument list, no shell, from the user's own terminal command


def add(kind: Kind, target: str) -> int:
    """Install by official id or git repository and say which ids it registered; wwft stays put."""
    new, repository = requirement(kind.official.get(target, target))
    if RECEIPT.is_file():
        tool = _receipt()
        kept = [r for r in tool["requirements"] if "git" not in r or _repository(r) != repository]
        return _reinstall(tool, kept, ["--with", new])
    before = registered(kind)
    code = run(_installer("install", new, f"wwft=={version('wwft')}"))
    importlib.invalidate_caches()
    added = sorted({found.id for found in registered(kind) - before})
    if code != 0:
        return code
    if not added:
        line = "installed, but it registers no new {group} entry: not a wwft {noun}, or not a newer one"
        print(t("cli.plugin_none", line, group=kind.group, noun=kind.noun))
        return code
    line = "{noun}s added: {ids}. {enable}; restart a running wwft server to see them."
    print(t("cli.plugin_added", line, noun=kind.noun, ids=", ".join(added), enable=kind.enable))
    return code


def uninstall(packages: set[str]) -> int:
    if RECEIPT.is_file():
        tool = _receipt()
        gone = {canonicalize_name(package) for package in packages}
        kept = [r for r in tool["requirements"] if canonicalize_name(r["name"]) not in gone]
        code = _reinstall(tool, kept, [])
        if len(kept) == len(tool["requirements"]):
            line = (
                "{packages} was not installed with --with: this command removes it only if no other plugin"
                " needs it."
            )
            print(t("plugin.not_with", line, packages=", ".join(sorted(packages))))
        return code
    return run(_installer("uninstall", *sorted(packages)))


def _unmappable(what: str) -> PackError:
    line = "can't rebuild the uv tool command: {receipt} records {what}; run uv tool install --force yourself"
    return PackError(t("plugin.receipt_unmappable", line, receipt=RECEIPT, what=what))


def _receipt() -> dict[str, Any]:
    """uv's record of this tool: the requirements (wwft's own first, then each --with) and any --python."""
    try:
        tool: dict[str, Any] = tomllib.loads(RECEIPT.read_text(encoding="utf-8"))["tool"]
        requirements = tool["requirements"]
    except (tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
        raise _unmappable("no [tool] requirements") from exc
    named = isinstance(requirements, list) and all(isinstance(r, dict) and "name" in r for r in requirements)
    if not (requirements and named and isinstance(tool.get("python", ""), str)):
        raise _unmappable("requirements or a python it can't read")
    unknown = sorted(set(tool) - {"requirements", "entrypoints", "python"})
    if unknown:
        raise _unmappable(", ".join(unknown))
    return tool


def _spec(entry: dict[str, Any]) -> str:
    """A receipt requirement as uv reads it on the command line (PEP 508, or a path for an editable)."""
    extras = f"[{','.join(entry['extras'])}]" if entry.get("extras") else ""
    unknown = sorted(
        set(entry) - ({"name", "extras", "editable"} if "editable" in entry else REQUIREMENT_KEYS)
    )
    if unknown:
        raise _unmappable(f"{', '.join(unknown)} for {entry['name']}")
    if "editable" in entry:
        return f"{entry['editable']}{extras}"
    marker = f" ; {entry['marker']}" if "marker" in entry else ""
    named = f"{entry['name']}{extras}"
    if "git" in entry:
        return f"{named} @ {_git_url(entry)}{marker}"
    if "url" in entry:
        fragment = f"#subdirectory={entry['subdirectory']}" if "subdirectory" in entry else ""
        return f"{named} @ {entry['url']}{fragment}{marker}"
    if "path" in entry or "directory" in entry:
        return f"{named} @ {Path(entry.get('path') or entry['directory']).as_uri()}{marker}"
    return f"{named}{entry.get('specifier', '')}{marker}"


def _git_url(entry: dict[str, Any]) -> str:
    """uv keeps the ref and subdirectory in the query; on the command line they are @ref and a fragment."""
    url = urlsplit(entry["git"])
    query = dict(parse_qsl(url.query))
    if url.fragment or set(query) - GIT_REFS - set(GIT_FRAGMENT):
        raise _unmappable(f"the git source {entry['git']!r} for {entry['name']}")
    ref = "".join(f"@{value}" for key, value in query.items() if key in GIT_REFS)  # uv records one
    fragment = "&".join(f"{key}={query[key]}" for key in GIT_FRAGMENT if key in query)
    return _repository(entry) + ref + (f"#{fragment}" if fragment else "")


def _repository(entry: dict[str, Any]) -> str:
    """A receipt git source as a `git+` URL without its ref, as `requirement` gives it."""
    return "git+" + urlsplit(str(entry["git"]))._replace(query="", fragment="").geturl()


def _reinstall(tool: dict[str, Any], requirements: list[dict[str, Any]], new: list[str]) -> int:
    """Print the `uv tool install --force` that makes the change last: uv upgrades only what it recorded."""
    wwft, *rest = requirements
    python = ["--python", tool["python"]] if "python" in tool else []
    target = ["--editable"] * ("editable" in wwft) + [_spec(wwft)]
    extra = [
        arg
        for entry in rest
        for arg in ("--with-editable" if "editable" in entry else "--with", _spec(entry))
    ]
    command = shlex.join(["uv", "tool", "install", "--force", *python, *target, *extra, *new])
    line = "wwft runs as a uv tool: run this, then restart a running wwft server:\n  {command}"
    print(t("plugin.uv_tool", line, command=command))
    return 0
