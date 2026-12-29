"""Setting layers: defaults < global < profile < saved search. A layer's override is stored in the
`preferences` table under `<layer>/<setting>`, so it is logged and undone like any other change."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from wwft.db import get_meta
from wwft.messages import t

GLOBAL = "global"
ACTIVE_PROFILE_KEY = "profile.active"
BAD_KEY = "give the layer as global, profile:<name> or search:<name>, and the setting without a /"
LAYER_TABLES = {"profile": "profiles", "search": "saved_searches"}
# Layers a search runs under, most specific first; settings resolve through them before global.
ACTIVE: ContextVar[tuple[str, ...]] = ContextVar("wwft_layers", default=())


class LayerError(Exception):
    pass


def field_key(layer: str, name: str) -> str:
    if not layer or "/" in name:
        raise LayerError(t("layer.bad_key", BAD_KEY))
    return name if layer == GLOBAL else f"{layer}/{name}"


def split_key(field: str) -> tuple[str, str]:
    layer, sep, name = field.rpartition("/")
    if sep and not layer:
        raise LayerError(t("layer.bad_key", BAD_KEY))
    return layer or GLOBAL, name


@contextmanager
def using(layers: list[str]) -> Iterator[None]:
    token = ACTIVE.set(tuple(layers))
    try:
        yield
    finally:
        ACTIVE.reset(token)


def check_layer(conn: sqlite3.Connection, layer: str) -> None:
    kind, _, name = layer.partition(":")
    if layer != GLOBAL and (kind not in LAYER_TABLES or not _exists(conn, kind, name)):
        message = "no such layer {layer}: use global, profile:<name> or search:<name> of an existing one"
        raise LayerError(t("layer.unknown", message, layer=layer))


def _exists(conn: sqlite3.Connection, kind: str, name: str) -> bool:
    found = conn.execute(f"SELECT 1 FROM {LAYER_TABLES[kind]} WHERE name = ?", (name,)).fetchone()  # noqa: S608 - the table name comes from LAYER_TABLES
    return found is not None


def layers_for(conn: sqlite3.Connection, profile: str | None, search: str | None = None) -> list[str]:
    """The layers to run under: the search's own, then the named or active profile."""
    profile = profile or get_meta(conn, ACTIVE_PROFILE_KEY)
    layers = [f"search:{search}"] if search else []
    if profile:
        layers.append(f"profile:{profile}")
    for layer in layers:
        check_layer(conn, layer)
    return layers
