"""Resume import from a file or URL. Errors name the source and the problem, never the resume's text."""

import hashlib
import io
import sqlite3
import warnings
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import docx
import httpx
from docx.opc.exceptions import PackageNotFoundError
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from urllib3.exceptions import DependencyWarning

from wwft.db import now
from wwft.settings import Store

# trafilatura pulls in urllib3's optional SOCKS support, which warns on import.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DependencyWarning)
    import trafilatura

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
        return trafilatura.extract(_decode(raw)) or ""
    return _decode(raw)


def _is_linkedin(host: str) -> bool:
    return any(host == h or host.endswith("." + h) for h in LINKEDIN_HOSTS)


def _fetch(url: str) -> tuple[str, bytes]:
    if _is_linkedin((urlparse(url).hostname or "").lower()):
        raise ResumeError(LINKEDIN_REFUSAL)
    try:
        response = httpx.get(url, follow_redirects=True, timeout=FETCH_TIMEOUT_SECONDS)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise ResumeError(f"could not fetch {url}: {type(exc).__name__}") from exc
    if _is_linkedin(response.url.host):
        raise ResumeError(LINKEDIN_REFUSAL)
    is_pdf = "application/pdf" in response.headers.get("content-type", "") or response.content.startswith(
        b"%PDF"
    )
    return ("pdf" if is_pdf else "html"), response.content


def _read_file(source: str) -> tuple[str, bytes]:
    path = Path(source).expanduser()
    kind = KINDS_BY_SUFFIX.get(path.suffix.lower())
    if kind is None:
        raise ResumeError(f"unsupported resume type {path.suffix!r}; use PDF, DOCX, Markdown or plain text")
    try:
        return kind, path.read_bytes()
    except OSError as exc:
        raise ResumeError(f"could not open {path}: {exc.strerror}") from exc


def load_resume(source: str) -> Resume:
    is_url = urlparse(source).scheme in ("http", "https")
    kind, raw = _fetch(source) if is_url else _read_file(source)
    text = _extract(kind, raw).strip()
    if not text:
        raise ResumeError("no text found in the resume; scanned, image-only PDFs are not supported")
    return Resume(source, kind, text, raw)


def store_resume(store: Store, resume: Resume) -> None:
    store.paths.resumes_dir.mkdir(parents=True, exist_ok=True)
    stored = store.paths.resumes_dir / f"{resume.sha256}{SUFFIX_BY_KIND[resume.kind]}"
    if not stored.exists():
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
