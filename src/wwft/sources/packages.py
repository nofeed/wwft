"""Source plugins as packages: which are installed, the official ones to add, and removing one."""

from typing import Any

from wwft import plugins
from wwft.messages import t
from wwft.packs import PackError
from wwft.sources import GROUP, load_sources

OFFICIAL_SOURCES = {"iprogrammatori": "https://github.com/nofeed/wwft-source-iprogrammatori"}
SOURCES = plugins.Kind(
    command="source",
    group=GROUP,
    official=OFFICIAL_SOURCES,
    noun="source",
    enable="Switch them on with `wwft set sources.enabled` or update_preferences in the chat",
)


def list_installed() -> dict[str, list[dict[str, Any]]]:
    """Installed sources, a broken registration with its reason; then the official ones to add."""
    found, rejected = load_sources()
    installed: list[dict[str, Any]] = [
        {"id": name, "name": it.adapter.info.name, "origin": it.origin, "version": it.version}
        for name, it in found.items()
    ]
    installed += [{"id": entry, "broken": reason} for entry, reason in rejected.items()]
    return {"installed": installed, "available": plugins.available(SOURCES, set(found))}


def remove(source: str) -> int:
    """Uninstall the packages that register a source id; wwft's own sources stay."""
    missing = t("source.not_installed", "no source {source!r} is installed", source=source)
    owners = plugins.owners(plugins.registered(SOURCES), source, missing)
    if "wwft" in owners:
        message = "{source} is built into wwft: switch it off with `wwft set sources.disabled` instead"
        raise PackError(t("source.built_in", message, source=source))
    return plugins.uninstall(owners)
