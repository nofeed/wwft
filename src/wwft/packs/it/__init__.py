"""The Italy market pack, built in until 0.2. Core reaches it only through the "wwft.markets" entry point."""

import gzip
import json
from importlib.resources import files
from typing import Any


def pack() -> dict[str, Any]:
    data = files(__name__)
    pack: dict[str, Any] = json.loads(data.joinpath("pack.json").read_text(encoding="utf-8"))
    municipalities: dict[str, Any] = json.loads(
        gzip.decompress(data.joinpath("municipalities.json.gz").read_bytes())
    )
    return pack | municipalities
