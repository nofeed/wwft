import gzip

import httpcore
import httpx
import pytest
import respx
from conftest import resume_text
from support.documents import write_pdf

from wwft import resume as resumes
from wwft.extract import extract_claims
from wwft.resume import LINKEDIN_REFUSAL, ResumeError, store_resume

SENTINEL = "Zyxwvut Sentinel-Line 4242"
pytestmark = pytest.mark.usefixtures("offline_dns")


def load_resume(source):
    return resumes.load_resume(source, max_download_mb=1)


@pytest.mark.parametrize("kind", ["md", "pdf", "docx"])
@pytest.mark.parametrize("name", ["en", "it"])
def test_reads_each_format(resume_file, name, kind):
    resume = load_resume(str(resume_file(name, kind)))
    assert resume.kind == {"md": "markdown", "pdf": "pdf", "docx": "docx"}[kind]
    assert "Esempio" in resume.text or "Example" in resume.text


def test_plain_text(tmp_path):
    path = tmp_path / "cv.txt"
    path.write_text("Location: Rome", encoding="utf-8")
    assert load_resume(str(path)).text == "Location: Rome"


@pytest.mark.parametrize(
    ("filename", "content", "message"),
    [
        ("cv.odt", b"x", "unsupported resume type"),
        ("cv.pdf", f"not a pdf {SENTINEL}".encode(), "could not read the PDF"),
        ("cv.docx", f"not a docx {SENTINEL}".encode(), "could not read the DOCX"),
        ("cv.txt", SENTINEL.encode("utf-16"), "not UTF-8"),
        ("cv.md", b"   \n", "no text found"),
    ],
)
def test_errors_never_carry_resume_text(tmp_path, filename, content, message):
    path = tmp_path / filename
    path.write_bytes(content)
    with pytest.raises(ResumeError, match=message) as info:
        load_resume(str(path))
    assert SENTINEL not in str(info.value)


def test_missing_file(tmp_path):
    with pytest.raises(ResumeError, match="could not open"):
        load_resume(str(tmp_path / "nope.pdf"))


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/in/someone",
        "https://it.linkedin.com/in/someone",
        "https://lnkd.in/abc",
        "https://linkedin。com/in/someone",
    ],
)
def test_linkedin_urls_are_refused_without_fetching(url):
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(url)
        with pytest.raises(ResumeError) as info:
            load_resume(url)
    assert str(info.value) == LINKEDIN_REFUSAL
    assert not route.called


def _redirect(url, to):
    return respx.get(url).respond(302, headers={"location": to})


@respx.mock
def test_a_redirect_through_linkedin_is_refused_before_fetching_it():
    _redirect("https://short.example/cv", "https://www.linkedin.com/in/someone")
    linkedin = _redirect("https://www.linkedin.com/in/someone", "https://cv.example/alex")
    with pytest.raises(ResumeError) as info:
        load_resume("https://short.example/cv")
    assert str(info.value) == LINKEDIN_REFUSAL
    assert not linkedin.called


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://cv.example/alex", "not an https page"),
        ("https://localhost/cv", "localhost is not a public address"),
        ("https://10.0.0.8/cv", "10.0.0.8 is not a public address"),
        ("https://[::1]/cv", "::1 is not a public address"),
        ("https://intranet.example/cv", "intranet.example is not a public address"),
    ],
)
@pytest.mark.parametrize("redirected", [False, True])
@respx.mock
def test_only_public_https_pages_are_fetched_at_every_hop(offline_dns, url, message, redirected):
    offline_dns["intranet.example"] = "192.168.1.20"
    target = respx.route(url=url)
    _redirect("https://short.example/cv", url)
    with pytest.raises(ResumeError, match=message):
        load_resume("https://short.example/cv" if redirected else url)
    assert not target.called


@respx.mock
def test_endless_redirects_are_refused():
    _redirect("https://short.example/cv", "https://short.example/cv")
    with pytest.raises(ResumeError, match="over 5 redirects"):
        load_resume("https://short.example/cv")


@pytest.mark.parametrize("headers", [{}, {"Content-Encoding": "gzip"}])
@respx.mock
def test_a_download_over_the_limit_is_refused(headers):
    page = b"a" * 1_000_001
    respx.get("https://cv.example/big").respond(
        200, content=gzip.compress(page) if headers else page, headers=headers
    )
    with pytest.raises(ResumeError, match="over 1 MB"):
        load_resume("https://cv.example/big")


def _serve(monkeypatch, headers):
    """Every connection gets this reply; returns the addresses connected to."""
    connected = []

    async def connect_tcp(backend, host, port, *args):
        connected.append((host, port))
        return httpcore.AsyncMockStream(
            [b"HTTP/1.1 200 OK\r\n%sContent-Length: 12\r\n\r\n<p>Hello</p>" % headers]
        )

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)
    return connected


def test_a_broken_compressed_page_is_refused_clearly(monkeypatch):
    _serve(monkeypatch, b"Content-Encoding: deflate\r\n")
    with pytest.raises(ResumeError, match="could not decompress https://cv.example/x"):
        load_resume("https://cv.example/x")


@pytest.mark.parametrize(
    ("site", "name"),
    [
        ("cv.example", "cv.example"),
        ("cv.example.", "cv.example."),
        ("münchen.example", "xn--mnchen-3ya.example"),
    ],
)
def test_the_download_connects_to_the_address_it_checked(offline_dns, monkeypatch, site, name):
    offline_dns[name] = "93.184.216.34"
    connected = _serve(monkeypatch, b"")
    assert load_resume(f"https://{site}/alex").text == "Hello"
    assert connected == [("93.184.216.34", 443)]


@respx.mock
def test_html_page_keeps_every_section_and_its_lines():
    early = "".join(
        f'<article class="job early"><h3>Developer at Sample Co {i}</h3>'
        f"<p>2010–201{i}</p><p>Built tools.</p></article>"
        for i in range(5)
    )
    page = (
        "<html><body><nav>Menu</nav><main><h1>Alex Example</h1><p>Location: Turin, Italy</p>"
        "<p>Backend engineer, fully remote, Python and PostgreSQL.</p>"
        f"<section><h2>Experience</h2>{early}</section>"
        "<section><h2>Education</h2><p>BSc Computer Science, Example University</p></section>"
        "<section><h2>Languages</h2><p>Italian (native) · English (native)</p></section>"
        "</main><footer>© Alex Example</footer></body></html>"
    )
    respx.get("https://cv.example/alex").mock(return_value=httpx.Response(200, html=page))
    resume = load_resume("https://cv.example/alex")
    assert resume.kind == "html"
    assert "Developer at Sample Co 4" in resume.text and "Education" in resume.text
    claims = {claim.field: claim.value for claim in extract_claims(resume.text, [])}
    assert claims["spoken_languages"] == [
        {"language": "it", "level": "native"},
        {"language": "en", "level": "native"},
    ]
    assert claims["locations"] == ["Turin, Italy"]
    assert claims["remote"] == "remote"
    assert set(claims["skills"]) == {"python", "postgresql"}


@respx.mock
def test_url_serving_a_pdf_uses_the_pdf_path(tmp_path):
    pdf = write_pdf(tmp_path / "cv.pdf", resume_text("it")).read_bytes()
    respx.get("https://cv.example/cv").mock(
        return_value=httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})
    )
    resume = load_resume("https://cv.example/cv")
    assert resume.kind == "pdf"
    assert "Sede: Milano" in resume.text


@respx.mock
def test_fetch_errors_name_the_url_only():
    respx.get("https://cv.example/gone").mock(return_value=httpx.Response(404))
    with pytest.raises(ResumeError, match="could not fetch https://cv.example/gone: HTTPStatusError"):
        load_resume("https://cv.example/gone")


def test_store_copies_the_file_and_dedupes_by_hash(store, resume_file):
    resume = load_resume(str(resume_file("en", "pdf")))
    store_resume(store, resume)
    store_resume(store, resume)
    rows = store.conn.execute("SELECT stored_file, sha256 FROM resumes").fetchall()
    assert len(rows) == 1
    copy = store.paths.resumes_dir / rows[0]["stored_file"]
    assert copy.read_bytes() == resume.raw
    assert copy.suffix == ".pdf"
