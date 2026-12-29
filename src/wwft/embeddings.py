"""Local text embeddings for ranking: which model, how resume and jobs are cut to fit it, stored vectors.

fastembed is imported lazily, so CLI commands that never rank stay fast.
"""

import asyncio
import sqlite3
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from fastembed import TextEmbedding

    from wwft.packs import RoleFamily

DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
E5_SMALL = "intfloat/multilingual-e5-small-int8"
OFF = "off"
# MiniLM reads 128 tokens, about 500 characters; longer text would be cut silently.
CHUNK_CHARS = 500
PREFIXES = {E5_SMALL: ("query: ", "passage: ")}
MODEL_ERRORS = (ImportError, OSError, ValueError, RuntimeError)


@cache
def _register_e5_small() -> None:
    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    TextEmbedding.add_custom_model(
        model=E5_SMALL,
        pooling=PoolingType.MEAN,
        normalization=True,
        sources=ModelSource(hf="intfloat/multilingual-e5-small"),
        dim=384,
        model_file="onnx/model_qint8_avx512_vnni.onnx",
        license="mit",
        size_in_gb=0.12,
    )


def supported_models() -> list[str]:
    from fastembed import TextEmbedding

    _register_e5_small()
    return [item["model"] for item in TextEmbedding.list_supported_models()]


@cache
def _model(name: str, cache_dir: Path) -> "TextEmbedding":
    from fastembed import TextEmbedding

    _register_e5_small()
    return TextEmbedding(name, cache_dir=str(cache_dir / "models"))


def encode(name: str, cache_dir: Path, texts: list[str]) -> np.ndarray:
    """Unit-length vectors, one row per text."""
    vectors = np.array(list(_model(name, cache_dir).embed(texts)), dtype=np.float32)
    return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)


def query_prefix(name: str) -> str:
    return PREFIXES.get(name, ("", ""))[0]


def passage_prefix(name: str) -> str:
    return PREFIXES.get(name, ("", ""))[1]


def chunks(text: str) -> list[str]:
    """Consecutive pieces of at most CHUNK_CHARS characters, split at line ends where possible."""
    size = CHUNK_CHARS
    pieces: list[str] = []
    current = ""
    for line in (line.strip() for line in text.splitlines()):
        for start in range(0, max(len(line), 1), size):
            part = line[start : start + size]
            if current and len(current) + len(part) + 1 > size:
                pieces.append(current)
                current = ""
            current = f"{current} {part}".strip()
    return [piece for piece in [*pieces, current] if piece]


def resume_vector(name: str, cache_dir: Path, text: str) -> np.ndarray:
    """The average of the resume's chunks, so the whole resume counts, not just its opening lines."""
    mean = encode(name, cache_dir, [query_prefix(name) + piece for piece in chunks(text)]).mean(axis=0)
    return mean / max(float(np.linalg.norm(mean)), 1e-12)


def job_text(job: dict[str, Any], name: str) -> str:
    return f"{passage_prefix(name)}{job['title']}\n{job['description'][:CHUNK_CHARS]}"


def family_text(family: "RoleFamily", name: str) -> str:
    words = [word for locale_words in family.synonyms.values() for word in locale_words]
    return f"{passage_prefix(name)}{family.name}. {family.description} {', '.join(words)}"


async def job_vectors(
    conn: sqlite3.Connection, name: str, cache_dir: Path, jobs: list[dict[str, Any]]
) -> dict[int, np.ndarray]:
    """Stored vectors for these jobs under this model, embedding only the ones not seen before.

    Encoding runs in a worker thread so the server's event loop never blocks; the database stays on it.
    """
    ids = [job["id"] for job in jobs]
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT job_id, vector FROM job_vectors WHERE model = ? AND job_id IN ({marks})",  # noqa: S608 - only ? marks are added
        [name, *ids],
    )
    found = {row["job_id"]: np.frombuffer(row["vector"], dtype=np.float32) for row in rows}
    missing = [job for job in jobs if job["id"] not in found]
    if missing:
        fresh = await asyncio.to_thread(encode, name, cache_dir, [job_text(job, name) for job in missing])
        with conn:
            conn.executemany(
                "INSERT OR REPLACE INTO job_vectors (job_id, model, vector) VALUES (?, ?, ?)",
                [(job["id"], name, vector.tobytes()) for job, vector in zip(missing, fresh, strict=True)],
            )
        found |= {job["id"]: vector for job, vector in zip(missing, fresh, strict=True)}
    return found
