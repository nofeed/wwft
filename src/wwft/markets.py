"""Market packs as packages: which are installed, which are active, and removing one no markets name."""

import json
import sqlite3
from typing import Any

from wwft import plugins
from wwft.layers import split_key
from wwft.messages import t
from wwft.packs import GROUP, PackError, installed_ids, load_pack
from wwft.settings import current

OFFICIAL = {"it": "https://github.com/nofeed/wwft-market-it"}
MARKETS = plugins.Kind(
    command="market",
    group=GROUP,
    official=OFFICIAL,
    noun="market pack",
    enable="Activate them with set_markets in the chat or `wwft set markets`",
)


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
    return {"installed": installed, "available": plugins.available(MARKETS, ids)}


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
    """Uninstall the packages that register a pack id, unless your markets name one of their ids."""
    found = plugins.registered(MARKETS)
    missing = t("market.not_installed", "no market pack {market!r} is installed", market=market)
    owners = plugins.owners(found, market, missing)
    active = _still_active(conn, {r.id for r in found if r.package in owners})
    if active:
        message = "{active} still in your markets: take them out with set_markets first"
        raise PackError(t("market.still_active", message, active="; ".join(active)))
    return plugins.uninstall(owners)
