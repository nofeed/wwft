"""Market packs as packages: which are installed, which are active, and installing them from the CLI only."""

import importlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
from importlib.metadata import distributions, version
from typing import Any, Literal, NamedTuple

from wwft.layers import split_key
from wwft.messages import t
from wwft.packs import GROUP, PackError, built_in, installed_ids, load_pack
from wwft.settings import current

# Official packs by id -> their git repository; none before 0.2, which reads them from a registry.
OFFICIAL: dict[str, str] = {}
# A git repository with a host and a path, optionally @tag or @branch: https, git+https or git+ssh.
REPOSITORY = re.compile(
    r"(?P<scheme>https|git\+https|git\+ssh)://(?:(?!-)[^\s/@#?]+@)?[A-Za-z0-9][A-Za-z0-9.-]*(?::\d+)?"
    r"/[^\s@#?]+(?:@(?!-)[^\s@#?]+)?"
)


def requirement(repository: str) -> str:
    found = REPOSITORY.fullmatch(repository)
    if not found:
        how = (
            "{repository!r} is not a git repository: give https://, git+https:// or git+ssh://host/path[@ref]"
        )
        raise PackError(t("market.bad_repository", how, repository=repository))
    return f"git+{repository}" if found["scheme"] == "https" else repository


def list_markets(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    """Installed packs, active or not, a broken one with its reason; then the official ones to add."""
    active = set(current(conn, "markets") or [])
    installed: list[dict[str, Any]] = []
    for market in installed_ids():
        try:
            pack = load_pack(market)
        except PackError as exc:
            installed.append({"id": market, "active": market in active, "broken": str(exc)})
            continue
        installed.append(
            {"id": market, "name": pack.name, "country": pack.country, "active": market in active}
        )
    ids = {row["id"] for row in installed}
    return {"installed": installed, "available": [pack for pack in available() if pack["id"] not in ids]}


def available() -> list[dict[str, str]]:
    """The official packs anyone can install, each with its command."""
    return [
        {"id": market, "install": f"wwft market add {repository}"} for market, repository in OFFICIAL.items()
    ]


def _installer(action: Literal["install", "uninstall"], *targets: str) -> list[str]:
    """uv when present, else pip, always into wwft's own environment."""
    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", action, "--python", sys.executable, *targets]
    return [sys.executable, "-m", "pip", action, *(["-y"] if action == "uninstall" else []), *targets]


class Registered(NamedTuple):
    market: str
    package: str
    version: str
    built_in: bool


def _registered() -> set[Registered]:
    """Every wwft.markets entry point with the distribution that registers it."""
    return {
        Registered(entry.name, dist.name, dist.version, built_in(entry))
        for dist in distributions()
        for entry in dist.entry_points.select(group=GROUP)
    }


def run(command: list[str]) -> int:
    return subprocess.run(command, check=False).returncode


def add(repository: str) -> tuple[int, list[str]]:
    """The installer's exit code and the pack ids the install registered anew; wwft itself stays as it is."""
    before = _registered()
    code = run(_installer("install", requirement(repository), f"wwft=={version('wwft')}"))
    importlib.invalidate_caches()
    return code, sorted({found.market for found in _registered() - before})


def _still_active(conn: sqlite3.Connection, ids: set[str]) -> list[str]:
    """Each layer whose markets name any of these ids: "de, at (profile:italy)"."""
    rows = conn.execute(
        "SELECT field, value FROM preferences WHERE field = 'markets' OR field LIKE '%/markets'"
    )
    named = ((split_key(row["field"])[0], json.loads(row["value"] or "[]")) for row in rows)
    return [
        f"{', '.join(m for m in markets if m in ids)} ({layer})"
        for layer, markets in named
        if ids & set(markets)
    ]


def remove(conn: sqlite3.Connection, market: str) -> int:
    """Uninstall the packages that register a pack id: never a built-in pack, nor one your markets name."""
    found = _registered()
    owners = {r.package for r in found if r.market == market}
    if not owners:
        raise PackError(t("market.not_installed", "no market pack {market!r} is installed", market=market))
    if any(r.built_in for r in found if r.market == market):
        message = "{market} is built in until 0.2; deactivate it with set_markets or `wwft set markets`"
        raise PackError(t("market.built_in", message, market=market))
    active = _still_active(conn, {r.market for r in found if r.package in owners})
    if active:
        message = "{active} still in your markets: take them out with set_markets first"
        raise PackError(t("market.still_active", message, active="; ".join(active)))
    return run(_installer("uninstall", *sorted(owners)))
