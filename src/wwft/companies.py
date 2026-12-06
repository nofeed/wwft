"""Company names compared without case, punctuation or legal-form suffixes (Srl, S.p.A., GmbH, Ltd...).

The full alias table (brands, subsidiaries, former names) comes later; this only removes noise.
"""

import re

from wwft.claims import normalize

LEGAL_FORMS = {
    "srl", "srls", "spa", "sapa", "sas", "snc", "scarl", "scrl", "soc", "coop", "cooperativa", "unipersonale",
    "gmbh", "ag", "kg", "ug", "ohg", "ltd", "limited", "llc", "llp", "inc", "corp", "corporation", "co",
    "plc", "sa", "sl", "slu", "sarl", "bv", "nv", "oy", "ab", "as", "aps",
}  # fmt: skip


def normalize_company(name: str) -> str:
    words = re.sub(r"[^\w\s]", " ", normalize(name).replace(".", "")).split()
    core = list(words)
    while len(core) > 1 and core[-1] in LEGAL_FORMS:
        core.pop()
    return " ".join(core)
