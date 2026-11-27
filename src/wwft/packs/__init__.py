"""Market packs: role taxonomies per market, discovered through the "wwft.packs" entry-point group.

Every entry point registered under a pack id contributes to that pack: a built-in one (or else the
first found) defines it, the rest add families and synonyms, merged by family id. A merge never
removes anything.
"""

import re
from importlib.metadata import entry_points
from importlib.resources import files

from pydantic import BaseModel, Field

from wwft.claims import normalize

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

    def words(self) -> set[str]:
        return {normalize(word) for locale_words in self.synonyms.values() for word in locale_words}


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
    return pack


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
        counts = {
            word: len(re.findall(rf"\b{re.escape(word)}\b", haystack)) for word in sorted(family.words())
        }
        found = [word for word, count in counts.items() if count]
        if found:
            hits.append((sum(counts.values()), family.id, found[0]))
    return sorted(hits, key=lambda hit: -hit[0])
