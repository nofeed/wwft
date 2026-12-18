import pytest
from conftest import resume_text

from wwft import extract
from wwft.claims import Claim, normalize, quotes_found
from wwft.extract import extract_claims
from wwft.extraction.vocabulary import vocabulary
from wwft.packs import load_pack


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Proﬁcient  in\tGo", "proficient in go"),
        ("devel-\noper", "developer"),
        ("English – C1", "english c1"),
        ("Full-Stack", "full stack"),
        ("soft­hyphen", "softhyphen"),
    ],
)
def test_normalize(raw, expected):
    assert normalize(raw) == expected


def test_quotes_must_all_be_in_the_resume():
    text = "Location: Milan\nEnglish – C1, spe-\ncialist"
    assert quotes_found(Claim(field="locations", value=["Milan"], quotes=["location:  milan"]), text)
    assert quotes_found(Claim(field="x", value=1, quotes=["English - C1", "specialist"]), text)
    assert not quotes_found(Claim(field="x", value=1, quotes=["English - C1", "Rome"]), text)
    assert not quotes_found(Claim(field="x", value=1, quotes=["  "]), text)


def _claims(name):
    return {c.field: c.value for c in extract_claims(resume_text(name), load_pack("it").role_families)}


def test_english_resume_prefills_only_stated_values():
    assert _claims("en") == {
        "spoken_languages": [
            {"language": "it", "level": "native"},
            {"language": "en", "level": "C1"},
            {"language": "de", "level": "B1"},
        ],
        "locations": ["Turin, Italy"],
        "remote": "remote",
        "role_families": ["backend", "platform"],
        "skills": ["python", "go", "java", "postgresql", "kubernetes"],
    }


def test_italian_cues():
    claims = _claims("it")
    assert claims["locations"] == ["Milano", "Bologna"]
    assert {"language": "it", "level": "native"} in claims["spoken_languages"]
    assert {"language": "en", "level": "B2"} in claims["spoken_languages"]
    assert claims["role_families"] == ["fullstack", "frontend"]
    assert "remote" not in claims


def test_a_resume_that_states_nothing_prefills_nothing():
    assert _claims("minimal") == {}


def test_extracted_quotes_verify_against_their_resume():
    for name in ("en", "it"):
        text = resume_text(name)
        assert all(quotes_found(claim, text) for claim in extract_claims(text, load_pack("it").role_families))


def test_a_bare_developer_word_does_not_add_the_it_family():
    found = extract_claims("Real estate developer, Milan", load_pack("it").role_families)
    claims = {c.field: c.value for c in found}
    assert "it" not in claims.get("role_families", [])


def test_a_pack_language_name_is_matched_literally(monkeypatch):
    found = vocabulary()
    names = found.code_by_name | {"swiss (german)": "de"}
    monkeypatch.setattr(extract, "vocabulary", lambda: found._replace(code_by_name=names))
    claim = extract.spoken_languages("Swiss (German): B2")
    assert claim and claim.value == [{"language": "de", "level": "B2"}]
