from collections.abc import Iterator
from pathlib import Path

import pytest
from support.documents import write_docx, write_pdf

from wwft.settings import Store, open_store

RESUMES = Path(__file__).parent / "fixtures" / "resumes"


@pytest.fixture(autouse=True)
def wwft_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "wwft-home"
    monkeypatch.setenv("WWFT_HOME", str(home))
    for name in ("WWFT_ADZUNA_APP_ID", "WWFT_ADZUNA_APP_KEY"):
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.fixture
def store() -> Iterator[Store]:
    with open_store() as opened:
        yield opened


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
