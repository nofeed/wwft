"""User-facing text goes through `t`, so message catalogs (I1) can replace the English defaults."""

from dataclasses import dataclass
from typing import Any

# locale -> code -> text; a code a catalog lacks falls back to the call site's English default.
CATALOGS: dict[str, dict[str, str]] = {"en": {}}
LOCALE = "en"


def t(code: str, default: str, **values: Any) -> str:
    return CATALOGS.get(LOCALE, {}).get(code, default).format(**values)


@dataclass(frozen=True)
class Message:
    """Text kept as a catalog code and its values; `t` renders it only when the result is built."""

    code: str
    default: str
    values: tuple[tuple[str, Any], ...] = ()
    quote: str | None = None  # a listing's own wording, shown as written

    @classmethod
    def of(cls, code: str, default: str, quote: str | None = None, **values: Any) -> "Message":
        return cls(code, default, tuple(sorted(values.items())), quote)

    @classmethod
    def stored(cls, fields: dict[str, Any]) -> "Message":
        """A message saved as its dataclass fields (`dataclasses.asdict`), to render in today's locale."""
        return cls(fields["code"], fields["default"], tuple(map(tuple, fields["values"])), fields["quote"])

    def general(self) -> str:
        return t(self.code, self.default, **dict(self.values))

    def render(self) -> str:
        return f'{self.general()}: "{self.quote}"' if self.quote else self.general()
