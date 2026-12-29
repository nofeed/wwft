"""Resume import from a file or URL. Errors name the source and the problem, never the resume's text."""

import asyncio
import hashlib
import io
import sqlite3
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import docx
import httpx
from docx.opc.exceptions import PackageNotFoundError
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from wwft.budget import open_http, page_request
from wwft.db import now
from wwft.employers import host
from wwft.pages import UNREAD, Refused, opened, pin_public, pinned_transport, read_body, require_https
from wwft.paths import private_file
from wwft.settings import Store
from wwft.sources import html_to_text

FETCH_TIMEOUT_SECONDS = 20
SUFFIX_BY_KIND = {"pdf": ".pdf", "docx": ".docx", "markdown": ".md", "text": ".txt", "html": ".html"}
KINDS_BY_SUFFIX = {suffix: kind for kind, suffix in SUFFIX_BY_KIND.items() if kind != "html"} | {
    ".markdown": "markdown"
}
LINKEDIN_HOSTS = ("linkedin.com", "lnkd.in")
LINKEDIN_REFUSAL = (
    "LinkedIn URLs are not supported: LinkedIn's terms forbid automated access and profiles sit behind "
    "a login. Use 'More > Save to PDF' on your LinkedIn profile and import that file instead."
)


class ResumeError(Exception):
    pass


@dataclass(frozen=True)
class Resume:
    source: str
    kind: str
    text: str
    raw: bytes

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.raw).hexdigest()


def _pdf_text(raw: bytes) -> str:
    try:
        return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(raw)).pages)
    except PyPdfError as exc:
        raise ResumeError("could not read the PDF") from exc


def _docx_text(raw: bytes) -> str:
    try:
        document = docx.Document(io.BytesIO(raw))
    except (PackageNotFoundError, zipfile.BadZipFile, KeyError) as exc:
        raise ResumeError("could not read the DOCX file") from exc
    cells = [cell.text for table in document.tables for row in table.rows for cell in row.cells]
    return "\n".join([p.text for p in document.paragraphs] + cells)


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ResumeError("the file is not UTF-8 text") from exc


def _extract(kind: str, raw: bytes) -> str:
    if kind == "pdf":
        return _pdf_text(raw)
    if kind == "docx":
        return _docx_text(raw)
    if kind == "html":
        return html_to_text(_decode(raw))
    return _decode(raw)


def _is_linkedin(host: str) -> bool:
    return any(host == h or host.endswith("." + h) for h in LINKEDIN_HOSTS)


async def _download(url: str, limit: int) -> tuple[str, bytes]:
    pins: dict[str, str] = {}

    async def check(hop: str) -> None:
        if _is_linkedin(host(str(httpx.URL(hop)))):
            raise ResumeError(LINKEDIN_REFUSAL)
        require_https(hop)
        await pin_public(hop, pins)

    async with open_http(FETCH_TIMEOUT_SECONDS, pinned_transport(pins)) as http:

        async def get(hop: str) -> httpx.Response:
            return await http.send(page_request(http, hop), stream=True, follow_redirects=False)

        async with asyncio.timeout(FETCH_TIMEOUT_SECONDS), opened(url, check, get) as (found, response, _):
            response.raise_for_status()
            raw = await read_body(found, response, limit)
    is_pdf = "application/pdf" in response.headers.get("content-type", "") or raw.startswith(b"%PDF")
    return ("pdf" if is_pdf else "html"), raw


def _fetch(url: str, limit: int) -> tuple[str, bytes]:
    try:
        return asyncio.run(_download(url, limit))
    except Refused as refused:
        raise ResumeError(str(refused)) from refused
    except zlib.error as exc:
        raise ResumeError(f"could not decompress {url}") from exc
    except UNREAD as exc:
        raise ResumeError(f"could not fetch {url}: {type(exc).__name__}") from exc


def _read_file(source: str) -> tuple[str, bytes]:
    path = Path(source).expanduser()
    kind = KINDS_BY_SUFFIX.get(path.suffix.lower())
    if kind is None:
        raise ResumeError(f"unsupported resume type {path.suffix!r}; use PDF, DOCX, Markdown or plain text")
    try:
        return kind, path.read_bytes()
    except OSError as exc:
        raise ResumeError(f"could not open {path}: {exc.strerror}") from exc


def load_resume(source: str, max_download_mb: int) -> Resume:
    is_url = urlparse(source).scheme in ("http", "https")
    kind, raw = _fetch(source, max_download_mb * 1_000_000) if is_url else _read_file(source)
    text = _extract(kind, raw).strip()
    if not text:
        raise ResumeError("no text found in the resume; scanned, image-only PDFs are not supported")
    return Resume(source, kind, text, raw)


def store_resume(store: Store, resume: Resume) -> None:
    stored = store.paths.resumes_dir / f"{resume.sha256}{SUFFIX_BY_KIND[resume.kind]}"
    if not stored.exists():
        private_file(stored)
        stored.write_bytes(resume.raw)
    with store.conn:
        store.conn.execute(
            "INSERT INTO resumes (source, kind, stored_file, text, sha256, imported_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(sha256) DO UPDATE SET imported_at = excluded.imported_at",
            (resume.source, resume.kind, stored.name, resume.text, resume.sha256, now()),
        )


def latest_resume(store: Store) -> sqlite3.Row | None:
    row: sqlite3.Row | None = store.conn.execute(
        "SELECT text, sha256 FROM resumes ORDER BY imported_at DESC, id DESC LIMIT 1"
    ).fetchone()
    return row


def latest_resume_text(store: Store) -> str | None:
    row = latest_resume(store)
    return row["text"] if row else None
