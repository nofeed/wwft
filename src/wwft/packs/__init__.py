"""Market packs: role taxonomies per market, discovered through the "wwft.packs" entry-point group.

Every entry point registered under a pack id contributes to that pack: a built-in one (or else the
first found) defines it, the rest add families and synonyms, merged by family id. A merge never
removes anything.
"""

import json
import re
from functools import cached_property
from importlib.metadata import entry_points
from importlib.resources import files
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from wwft.claims import normalize
from wwft.paths import resolve_paths

GROUP = "wwft.packs"
DEFAULT_MARKET = "it"


class PackError(Exception):
    pass


class RoleFamily(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str
    description: str
    synonyms: dict[str, list[str]]
    keywords: list[str] = Field(default_factory=list)
    # A subfamily names its group (backend -> it); a job in the group but no subfamily is "unclear".
    group: str | None = None
    # ISCO-08 codes this family covers; `wwft pack build` fills in the ESCO occupations under them.
    isco: list[str] = Field(default_factory=list)

    def words(self) -> set[str]:
        return {normalize(word) for locale_words in self.synonyms.values() for word in locale_words}

    @cached_property
    def pattern(self) -> re.Pattern[str]:
        words = sorted(self.words(), key=len, reverse=True)
        return re.compile(rf"\b(?:{'|'.join(re.escape(word) for word in words)})\b")


class Company(BaseModel):
    name: str
    ats: str
    slug: str


class MarketPack(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    version: int = Field(ge=1)
    name: str
    country: str = Field(pattern=r"^[A-Z]{2}$")
    locales: list[str]
    role_families: list[RoleFamily]
    companies: list[Company] = Field(default_factory=list)

    def family_ids(self) -> list[str]:
        return [family.id for family in self.role_families]


def italy() -> MarketPack:
    return MarketPack.model_validate_json(files("wwft.packs").joinpath("it.json").read_text(encoding="utf-8"))


def _merge(base: MarketPack, extra: MarketPack) -> MarketPack:
    families = {family.id: family.model_copy(deep=True) for family in base.role_families}
    for family in extra.role_families:
        if family.id not in families:
            families[family.id] = family
            continue
        synonyms = families[family.id].synonyms
        for locale, words in family.synonyms.items():
            known = synonyms.setdefault(locale, [])
            known.extend(word for word in words if word not in known)
        keywords = families[family.id].keywords
        keywords.extend(word for word in family.keywords if word not in keywords)
    locales = base.locales + [locale for locale in extra.locales if locale not in base.locales]
    companies = base.companies + [c for c in extra.companies if c not in base.companies]
    update = {"role_families": list(families.values()), "locales": locales, "companies": companies}
    return base.model_copy(update=update)


def load_pack(market: str) -> MarketPack:
    pack: MarketPack | None = None
    # Built-in packs define, plugins extend.
    ordered = sorted(entry_points(group=GROUP, name=market), key=lambda e: not e.module.startswith("wwft."))
    for entry in ordered:
        contributed = MarketPack.model_validate(entry.load()())
        if contributed.id != market:
            raise PackError(
                f"entry point {entry.value} registered as {market!r} returns pack {contributed.id!r}"
            )
        pack = contributed if pack is None else _merge(pack, contributed)
    if pack is None:
        installed = sorted({entry.name for entry in entry_points(group=GROUP)})
        raise PackError(f"no market pack {market!r} is installed; installed: {', '.join(installed)}")
    return _with_esco(pack)


def esco_build_path(pack_id: str) -> Path:
    return resolve_paths().data_dir / "packs" / f"{pack_id}.esco.json"


def esco_build(pack_id: str) -> dict[str, Any] | None:
    path = esco_build_path(pack_id)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _with_esco(pack: MarketPack) -> MarketPack:
    """Add the locally built ESCO occupation labels to each family's synonyms, if a build exists."""
    built = esco_build(pack.id)
    if not built:
        return pack
    families = []
    for family in pack.role_families:
        synonyms = {locale: list(words) for locale, words in family.synonyms.items()}
        for locale, labels in built["families"].get(family.id, {}).items():
            known = synonyms.setdefault(locale, [])
            known.extend(label for label in labels if label not in known)
        families.append(family.model_copy(update={"synonyms": synonyms}))
    return pack.model_copy(update={"role_families": families})


def load_packs(markets: list[str]) -> list[MarketPack]:
    return [load_pack(market) for market in markets]


def all_families(packs: list[MarketPack]) -> list[RoleFamily]:
    """Role families across markets; the first market's definition of an id wins."""
    seen: dict[str, RoleFamily] = {}
    for pack in packs:
        for family in pack.role_families:
            seen.setdefault(family.id, family)
    return list(seen.values())


def family_hits(text: str, families: list[RoleFamily]) -> list[tuple[int, str, str]]:
    """(occurrences, family id, first synonym found) for each family named in text, most named first."""
    haystack = normalize(text)
    hits = []
    for family in families:
        found = family.pattern.findall(haystack)
        if found:
            hits.append((len(found), family.id, found[0]))
    return sorted(hits, key=lambda hit: -hit[0])


def with_subfamilies(selected: list[str], families: list[RoleFamily]) -> set[str]:
    """Choosing a group (it) means all its subfamilies too."""
    return set(selected) | {family.id for family in families if family.group in selected}


def groups_of(ids: set[str], families: list[RoleFamily]) -> set[str]:
    return {family.group for family in families if family.id in ids and family.group}
