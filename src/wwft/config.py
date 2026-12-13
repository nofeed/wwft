"""API keys in config.toml, one table per source; WWFT_<SOURCE>_<FIELD> env vars override them."""

import os
import tomllib
from typing import Any

import tomli_w

from wwft.paths import Paths


def _read(paths: Paths) -> dict[str, Any]:
    if not paths.config_file.exists():
        return {}
    return tomllib.loads(paths.config_file.read_text(encoding="utf-8"))


def env_name(source: str, field: str) -> str:
    return f"WWFT_{source}_{field}".upper()


def get_key(paths: Paths, source: str, field: str) -> str | None:
    from_env = os.environ.get(env_name(source, field))
    if from_env:
        return from_env
    value = _read(paths).get("sources", {}).get(source, {}).get(field)
    return value or None


def source_keys(paths: Paths, source: str, fields: tuple[str, ...]) -> dict[str, str]:
    """The keys an adapter is built with; a missing one is empty."""
    return {field: get_key(paths, source, field) or "" for field in fields}


def set_key(paths: Paths, source: str, field: str, value: str | None) -> None:
    data = _read(paths)
    table = data.setdefault("sources", {}).setdefault(source, {})
    if value is None:
        table.pop(field, None)
    else:
        table[field] = value
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    # Created private, so a key is never in a world-readable file; chmod covers files made earlier.
    # POSIX only; on Windows the file inherits the user profile's ACL.
    paths.config_file.touch(mode=0o600, exist_ok=True)
    if os.name == "posix":
        paths.config_file.chmod(0o600)
    paths.config_file.write_text(tomli_w.dumps(data), encoding="utf-8")
