"""Company names compared without case, punctuation or legal-form suffixes (Srl, S.p.A., GmbH, Ltd...).

Each market pack lists its own country's legal forms; the international ones here cover jobs outside
any pack (the remote market). The full alias table (brands, subsidiaries, former names) comes later.
"""

import re

from wwft.claims import normalize
from wwft.packs import MarketPack

INTERNATIONAL_LEGAL_FORMS = {
    "gmbh", "ag", "kg", "ug", "ohg", "ltd", "limited", "llc", "llp", "inc", "corp", "corporation", "co",
    "plc", "sa", "sl", "slu", "sarl", "bv", "nv", "oy", "ab", "as", "aps",
}  # fmt: skip


def _words(text: str) -> list[str]:
    return re.sub(r"[^\w\s]", " ", normalize(text).replace(".", "")).split()


def legal_forms(packs: list[MarketPack]) -> frozenset[str]:
    return frozenset(INTERNATIONAL_LEGAL_FORMS).union(
        word for pack in packs for suffix in pack.legal_suffixes for word in _words(suffix)
    )


def normalize_company(name: str, forms: frozenset[str]) -> str:
    core = _words(name)
    while len(core) > 1 and core[-1] in forms:
        core.pop()
    return " ".join(core)


def without_company(text: str, company: str | None) -> str:
    pattern = rf"(?<!\w){re.escape(company)}(?!\w)" if company else r"(?!)"
    return re.sub(pattern, lambda m: " " * len(m[0]), text, flags=re.IGNORECASE)
