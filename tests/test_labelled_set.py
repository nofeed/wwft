import json
import re
from pathlib import Path

import pytest

DIR = Path(__file__).parent / "fixtures" / "labelled"
PUBLIC = DIR / "listings.jsonl"
PRIVATE = DIR / "private" / "adzuna.jsonl"
SCALAR = {
    "salary",
    "seniority_stated",
    "ad_language",
    "contract_type",
    "employer",
    "agency_name",
    "min_experience_years",
}
FIELDS = SCALAR | {"seniority_inferred", "skills", "spoken_languages", "sources_disagree"}
CEFR = {"A1", "A2", "B1", "B2", "C1", "C2"}
NATIVE = re.compile(
    r"native|madrelingua|mother tongue|muttersprach|langue maternelle|lengua materna|nativo", re.I
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"\+\d[\d ()./-]{7,}\d|(?<![\w-])\d{3,}[ ./]\d{3,}[ ./]\d{3,}(?![\w-])")


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(scope="module")
def records() -> list[dict]:
    return load(PUBLIC)


@pytest.fixture(params=[PUBLIC, PRIVATE], ids=["public", "private"])
def any_records(request: pytest.FixtureRequest) -> list[dict]:
    if not request.param.exists():
        pytest.skip(f"{request.param.name} is not in this checkout")
    return load(request.param)


def quotes(record: dict) -> list[tuple[str, str | None]]:
    labels = record["labels"]
    found = [(f, labels[f]["quote"]) for f in SCALAR if labels[f]["value"] != "unknown"]
    found += [("seniority_inferred", q) for q in labels["seniority_inferred"]["quotes"]]
    found += [("skills", item["quote"]) for item in labels["skills"]]
    found += [("spoken_languages", item["quote"]) for item in labels["spoken_languages"]]
    found += [("sources_disagree", q) for item in labels["sources_disagree"] for q in item["quotes"]]
    return found


def test_size_and_mix(records: list[dict]) -> None:
    assert len(records) >= 100
    assert sum(not r["tech"] for r in records) / len(records) >= 0.30
    assert {"IT", "EN"} <= {r["language"] for r in records}
    assert len({r["id"] for r in records}) == len(records)


def test_no_adzuna_in_public_set(records: list[dict]) -> None:
    assert all(r["source"] != "adzuna" for r in records)


def test_no_email_or_phone_in_public_set() -> None:
    raw = PUBLIC.read_text(encoding="utf-8")
    assert not EMAIL.search(raw)
    assert not PHONE.search(raw)


def test_no_personal_name_in_public_urls(records: list[dict]) -> None:
    for record in records:
        if "Company: [name]" in record["text"]:
            assert "/companies/" not in record["url"], record["id"]


def test_schema(any_records: list[dict]) -> None:
    for record in any_records:
        labels = record["labels"]
        assert set(labels) == FIELDS, record["id"]
        for skill in labels["skills"]:
            assert set(skill) == {"name", "quote", "requirement"}, record["id"]
            assert skill["requirement"] in {"required", "desirable", "example", "unknown"}, record["id"]
        for item in labels["spoken_languages"]:
            assert set(item) == {"language", "level", "required", "quote"}, record["id"]
            assert item["required"] in {"required", "optional", "unknown"}, record["id"]
            assert item["level"] is None or item["level"] in CEFR, record["id"]
            if item["level"] and item["level"] not in item["quote"]:
                assert item["level"] == "C2" and NATIVE.search(item["quote"]), record["id"]
        assert all(set(item) == {"field", "quotes"} for item in labels["sources_disagree"]), record["id"]
        assert set(labels["seniority_inferred"]) == {"value", "quotes"}, record["id"]
        salary = labels["salary"]
        assert ("salary_doubtful" in salary) == (salary["value"] != "unknown"), record["id"]


def test_every_value_has_a_quote_in_the_text(any_records: list[dict]) -> None:
    for record in any_records:
        labels = record["labels"]
        for field in SCALAR:
            if labels[field]["value"] == "unknown":
                assert not labels[field]["quote"], f"{record['id']} {field}"
        inferred = labels["seniority_inferred"]
        assert bool(inferred["quotes"]) == (inferred["value"] != "unknown")
        for field, quote in quotes(record):
            assert quote, f"{record['id']} {field}"
            assert quote in record["text"], f"{record['id']} {field}"
