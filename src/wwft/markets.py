"""Market packs as packages: which are installed, which are active, and installing them from the CLI only."""

import importlib
import shutil
import sqlite3
import subprocess
import sys
from importlib.metadata import entry_points
from typing import Any, Literal

from wwft.layers import field_key
from wwft.messages import t
from wwft.packs import GROUP, NAME_PATTERN, PackError, built_in, installed_packs
from wwft.settings import Change, Store, current, resolve, set_setting

# Official packs published as wwft-market-<id>; none before 0.2, when it moves out of core.
OFFICIAL: tuple[str, ...] = ()
GIT = ("git+https://", "git+ssh://")


def requirement(source: str) -> str:
    """What uv or pip installs for a pack id or its git repository, with an optional @tag or @branch."""
    if NAME_PATTERN.match(source):
        return f"wwft-market-{source}"
    if source.startswith(GIT):
        return source
    if source.startswith("https://"):
        return f"git+{source}"
    how = "{source!r} is neither a market pack id (de) nor a repository (https://, git+https://, git+ssh://)"
    raise PackError(t("market.bad_source", how, source=source))


def list_markets(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    active = set(current(conn, "markets") or [])
    packs = installed_packs()
    installed = [
        {"id": pack.id, "name": pack.name, "country": pack.country, "active": pack.id in active}
        for pack in packs
    ]
    ids = {pack.id for pack in packs}
    return {"installed": installed, "available": [pack for pack in available() if pack["id"] not in ids]}


def available() -> list[dict[str, str]]:
    """The official packs anyone can install, each with its command; 0.2 reads them from a registry."""
    return [{"id": market, "install": f"wwft market add {market}"} for market in OFFICIAL]


def _installer(action: Literal["install", "uninstall"], *targets: str) -> list[str]:
    """uv when present, else pip, always into wwft's own environment."""
    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", action, "--python", sys.executable, *targets]
    return [sys.executable, "-m", "pip", action, *(["-y"] if action == "uninstall" else []), *targets]


def _registered() -> set[tuple[str, str, str | None]]:
    """(pack id, target, distribution version) for every wwft.markets entry point."""
    return {
        (entry.name, entry.value, entry.dist.version if entry.dist else None)
        for entry in entry_points(group=GROUP)
    }


def run(command: list[str]) -> int:
    return subprocess.run(command, check=False).returncode


def add(source: str) -> tuple[int, list[str]]:
    """The installer's exit code and the pack ids the install registered anew."""
    before = _registered()
    code = run(_installer("install", requirement(source)))
    importlib.invalidate_caches()
    return code, sorted({market for market, _, _ in _registered() - before})


def distributions(market: str) -> list[str]:
    """The installed distributions that register a pack id; a built-in pack is never removed."""
    entries = entry_points(group=GROUP, name=market)
    if not entries:
        raise PackError(t("market.not_installed", "no market pack {market!r} is installed", market=market))
    if any(built_in(entry) for entry in entries):
        message = "{market} is built in until 0.2; deactivate it with set_markets or `wwft set markets`"
        raise PackError(t("market.built_in", message, market=market))
    return sorted({entry.dist.name for entry in entries if entry.dist})


def remove(store: Store, market: str) -> tuple[int, Change | None]:
    """Uninstall a pack, then take it out of your markets (a logged change); never your last market."""
    layer, active, _ = resolve(store.conn, "markets")
    remaining = [name for name in active or [] if name != market]
    if active and not remaining:
        message = "{market} is your only market: set another with set_markets or `wwft set markets` first"
        raise PackError(t("market.last", message, market=market))
    code = run(_installer("uninstall", *distributions(market)))
    if code or remaining == (active or []):
        return code, None
    return code, set_setting(store, field_key(layer, "markets"), remaining, "user")
