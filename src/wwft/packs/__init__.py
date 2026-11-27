"""Market packs: role taxonomies per market, discovered through the "wwft.packs" entry-point group.

Every entry point registered under a pack id contributes to that pack: a built-in one (or else the
first found) defines it, the rest add families and synonyms, merged by family id. A merge never
removes anything.
"""

from importlib.metadata import entry_points
from importlib.resources import files

from pydantic import BaseModel, Field

GROUP = "wwft.packs"
DEFAULT_MARKET = "it"


class PackError(Exception):
    pass


class RoleFamily(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str
    description: str
    synonyms: dict[str, list[str]]


class MarketPack(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    version: int = Field(ge=1)
    name: str
    country: str = Field(pattern=r"^[A-Z]{2}$")
    locales: list[str]
    role_families: list[RoleFamily]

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
    locales = base.locales + [locale for locale in extra.locales if locale not in base.locales]
    return base.model_copy(update={"role_families": list(families.values()), "locales": locales})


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
        raise PackError(f"no market pack {market!r} is installed")
    return pack
