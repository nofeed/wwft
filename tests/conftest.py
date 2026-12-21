import ipaddress
import re
import socket
import zlib
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import numpy as np
import pytest
from support.documents import write_docx, write_pdf

from wwft import embeddings, esco, plugins
from wwft.budget import Budget, RecordingClient
from wwft.settings import Store, mark_setup_complete, open_store, set_setting

RESUMES = Path(__file__).parent / "fixtures" / "resumes"


@pytest.fixture(autouse=True)
def wwft_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "wwft-home"
    monkeypatch.setenv("WWFT_HOME", str(home))
    for name in ("WWFT_ADZUNA_APP_ID", "WWFT_ADZUNA_APP_KEY", "WWFT_JOOBLE_KEY"):
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.fixture(autouse=True)
def fake_model(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """A bag-of-words stand-in for the embedding model: deterministic, offline, no download."""
    calls: list[list[str]] = []

    def encode(name: str, cache_dir: Path, texts: list[str]) -> np.ndarray:
        calls.append(texts)
        rows = np.zeros((len(texts), 256), dtype=np.float32)
        for row, text in zip(rows, texts, strict=True):
            for word in re.findall(r"\w+", text.lower()):
                row[zlib.crc32(word.encode()) % 256] += 1
        return rows / np.maximum(np.linalg.norm(rows, axis=1, keepdims=True), 1e-12)

    monkeypatch.setattr(embeddings, "encode", encode)
    return calls


PUBLIC_ADDRESS = "93.184.216.34"


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reaches the network: connecting anywhere but this machine fails the test."""
    real = socket.socket.connect

    def connect(sock: socket.socket, address: object) -> None:
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0]  # type: ignore[index]
            if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
                pytest.fail(f"a test tried to reach {host}: tests stay offline")
        real(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture
def offline_dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Host names resolve without DNS: to a public address, or to what a test puts in the map."""
    real = socket.getaddrinfo
    names: dict[str, str] = {}

    def resolve(host: str, port: object, *args: object, **kwargs: object) -> list[tuple[object, ...]]:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if host != "localhost":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (names.get(host, PUBLIC_ADDRESS), port))]
        return real(host, port, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return names


@pytest.fixture
def offline_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """The embedding model can't be downloaded or loaded."""

    def offline(*args: object) -> np.ndarray:
        raise OSError("no network")

    monkeypatch.setattr(embeddings, "encode", offline)


@pytest.fixture(autouse=True)
def offline_esco(monkeypatch: pytest.MonkeyPatch) -> str:
    """Tests never reach ESCO: its address is an unreachable local port unless a test mocks it."""
    address = "http://127.0.0.1:9/esco/api"
    monkeypatch.setattr(esco, "API", address)
    return address


@pytest.fixture
def uv_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """wwft as a `uv tool install`: the receipt uv keeps at the environment's root, for a test to write."""
    receipt = tmp_path / "uv-receipt.toml"
    monkeypatch.setattr(plugins, "RECEIPT", receipt)
    return receipt


@pytest.fixture
def store() -> Iterator[Store]:
    with open_store() as opened:
        yield opened


@pytest.fixture
async def source_client(store: Store) -> AsyncIterator[RecordingClient]:
    """The client an adapter gets in a search, with a budget no test reaches."""
    async with httpx.AsyncClient() as http:
        yield RecordingClient(http, Budget(store.conn, "test", 6000), "test", 10, 20)


@pytest.fixture
def in_italy(store: Store) -> Store:
    set_setting(store, "markets", ["it"], "user")
    return store


@pytest.fixture
def ready(in_italy):
    store = in_italy
    for name, value in {
        "role_families": ["backend", "platform"],
        "locations": ["Milano"],
        "remote": "any",
        "work_rights": ["EU"],
        "salary_floor": {"amount": 45000, "currency": "EUR"},
        "sources.adzuna.app_id": "test-id",
        "sources.adzuna.app_key": "test-key",
    }.items():
        set_setting(store, name, value, "user")
    mark_setup_complete(store.conn)
    return store


def resume_text(name: str) -> str:
    return (RESUMES / f"{name}.md").read_text(encoding="utf-8")


@pytest.fixture
def resume_file(tmp_path: Path):
    """resume_file("en", "pdf") writes the synthetic resume in that format and returns its path."""

    def build(name: str, kind: str) -> Path:
        target = tmp_path / f"{name}.{kind}"
        if kind == "pdf":
            return write_pdf(target, resume_text(name))
        if kind == "docx":
            return write_docx(target, resume_text(name))
        target.write_text(resume_text(name), encoding="utf-8")
        return target

    return build
