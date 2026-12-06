"""User-facing text goes through `t`, so message catalogs (I1) can replace the English defaults."""

from typing import Any


def t(code: str, default: str, **values: Any) -> str:
    return default.format(**values)
