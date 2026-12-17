import json
import re
from collections import Counter
from pathlib import Path
from typing import get_args
from urllib.parse import urlparse

import pytest

from wwft.extraction.models import Compliance, ContractType, Practical, ReservedCategory
from wwft.packs import load_pack

DIR = Path(__file__).parent / "fixtures" / "labelled"
PUBLIC = DIR / "listings.jsonl"
PRIVATE = [DIR / "private" / f"{source}.jsonl" for source in ("adzuna", "arbeitnow", "remotive")]
SCALAR = {
    "salary",
    "seniority_stated",
    "ad_language",
    "employer",
    "agency_name",
    "min_experience_years",
}
FIELDS = SCALAR | {"seniority_inferred", "contract_type", "skills", "spoken_languages", "sources_disagree"}
CONTRACT_TYPES = set(get_args(ContractType))
# One-value fields only some records label: working_time in the public set only, reserved_category,
# evergreen and work_mode (Italian ads) where the ad states them.
OPTIONAL = {"working_time", "reserved_category", "evergreen", "work_mode"}
RESERVED = set(get_args(ReservedCategory))
# List fields only some records label, with their values: compliance where the ad has an issue (T19),
# practical and certificates in the Italian ads that state them (T15).
LIST_OPTIONAL = {
    "compliance": set(get_args(Compliance)),
    "practical": set(get_args(Practical)),
    "certificates": set(load_pack("it").practical_words.certificates),
}
CEFR = {"A1", "A2", "B1", "B2", "C1", "C2"}
SALARY = {
    "min", "max", "currency", "period", "ral", "includes_variable", "pay_basis", "pay_basis_assumed",
    "payments_per_year",
}  # fmt: skip
PAY_BASES = {"employee_gross", "employee_net", "freelance_fee", "day_rate", "hourly", "stipend", None}
# Each source's own hosts; Greenhouse's absolute_url is the employer's career site for two boards.
HOSTS = {
    "greenhouse": {
        "boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io",
        "careers.datadoghq.com", "jobs.elastic.co",
    },
    "lever": {"jobs.lever.co", "jobs.eu.lever.co"},
    "workable": {"apply.workable.com"},
}  # fmt: skip
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"\+\d[\d ()./-]{7,}\d|(?<![\w-])\d{3,}[ ./]\d{3,}[ ./]\d{3,}(?![\w-])")


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(scope="module")
def records() -> list[dict]:
    return load(PUBLIC)


@pytest.fixture(params=[PUBLIC, *PRIVATE], ids=lambda path: path.stem)
def any_records(request: pytest.FixtureRequest) -> list[dict]:
    if not request.param.exists():
        pytest.skip(f"{request.param.name} is not in this checkout")
    return load(request.param)


def scalars(labels: dict) -> set[str]:
    """The one-value fields a record labels."""
    return SCALAR | (OPTIONAL & set(labels))


def quotes(record: dict) -> list[tuple[str, str | None]]:
    labels = record["labels"]
    found = [(f, labels[f]["quote"]) for f in scalars(labels) if labels[f]["value"] != "unknown"]
    found += [("seniority_inferred", q) for q in labels["seniority_inferred"]["quotes"]]
    found += [("contract_type", item["quote"]) for item in labels["contract_type"]]
    found += [(field, item["quote"]) for field in LIST_OPTIONAL for item in labels.get(field, [])]
    found += [("skills", item["quote"]) for item in labels["skills"]]
    found += [("spoken_languages", item["quote"]) for item in labels["spoken_languages"]]
    found += [("sources_disagree", q) for item in labels["sources_disagree"] for q in item["quotes"]]
    salary = labels["salary"]
    found += [
        ("salary", q) for q in (salary.get("payments_quote"), salary.get("target", {}).get("quote")) if q
    ]
    return found


def test_size_and_mix(records: list[dict]) -> None:
    assert len(records) >= 100
    assert sum(not r["tech"] for r in records) / len(records) >= 0.30
    assert {"IT", "EN"} <= {r["language"] for r in records}
    assert len({r["id"] for r in records}) == len(records)


def test_the_italian_part_states_every_pay_form(records: list[dict]) -> None:
    pay = [r["labels"]["salary"]["value"] for r in records if r["language"] == "IT"]
    pay = [value for value in pay if value != "unknown"]
    assert len(pay) >= 20
    assert {"employee_net", "hourly", "day_rate", "stipend"} <= {value["pay_basis"] for value in pay}
    assert any(value["payments_per_year"] == 14 for value in pay)
    assert any(value["min"] is None for value in pay) and any(value["max"] is None for value in pay)


def test_the_language_mix_matches_the_readme(records: list[dict]) -> None:
    assert Counter(r["language"] for r in records) == {"IT": 127, "EN": 76, "other": 8}


def test_a_few_italian_ads_were_published_after_the_pay_transparency_deadline(records: list[dict]) -> None:
    published = [r["published"] for r in records if r["language"] == "IT" and "published" in r]
    assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) for day in published)
    assert sum(day > "2026-06-07" for day in published) >= 3


def test_public_set_holds_only_employer_ats_listings_with_their_fetch_date(records: list[dict]) -> None:
    # Aggregator terms forbid republishing (source terms rulings, 10 Dec): their records stay private.
    assert {r["source"] for r in records} <= HOSTS.keys()
    assert all(urlparse(r["url"]).netloc in HOSTS[r["source"]] for r in records)
    assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", r["fetched"]) for r in records)
    assert all("country" in r for r in records)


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
        assert FIELDS <= set(labels) <= FIELDS | OPTIONAL | set(LIST_OPTIONAL), record["id"]
        listed = [(field, item) for field in LIST_OPTIONAL for item in labels.get(field, [])]
        for field, item in listed:
            assert set(item) == {"value", "quote"} and item["value"] in LIST_OPTIONAL[field], record["id"]
        if "reserved_category" in labels:
            assert labels["reserved_category"]["value"] in RESERVED, record["id"]
        if "evergreen" in labels:
            assert labels["evergreen"]["value"] is True, record["id"]
        if "work_mode" in labels:
            assert labels["work_mode"]["value"] in {"hybrid", "remote"}, record["id"]
        for contract in labels["contract_type"]:
            assert set(contract) - {"agency_term"} == {"value", "quote"}, record["id"]
            assert contract["value"] in CONTRACT_TYPES, record["id"]
            assert ("agency_term" in contract) == (contract["value"] == "agency_temp"), record["id"]
        for skill in labels["skills"]:
            assert set(skill) == {"name", "quote", "requirement"}, record["id"]
            assert skill["requirement"] in {"required", "desirable", "example", "unknown"}, record["id"]
        for item in labels["spoken_languages"]:
            assert set(item) == {"language", "level", "required", "quote"}, record["id"]
            assert item["required"] in {"required", "optional", "unknown"}, record["id"]
            assert item["level"] is None or item["level"] in CEFR, record["id"]
        assert all(set(item) == {"field", "quotes"} for item in labels["sources_disagree"]), record["id"]
        assert set(labels["seniority_inferred"]) == {"value", "quotes"}, record["id"]
        salary = labels["salary"]
        assert ("salary_doubtful" in salary) == (salary["value"] != "unknown"), record["id"]
        if salary["value"] != "unknown":
            assert set(salary["value"]) == SALARY, record["id"]
            assert salary["value"]["pay_basis"] in PAY_BASES, record["id"]
            assert bool(salary["payments_quote"]) == bool(salary["value"]["payments_per_year"]), record["id"]


def test_the_public_set_labels_working_time(records: list[dict]) -> None:
    for record in records:
        assert record["labels"]["working_time"]["value"] in {"full_time", "part_time", "unknown"}, record[
            "id"
        ]


def test_every_value_has_a_quote_in_the_text(any_records: list[dict]) -> None:
    for record in any_records:
        labels = record["labels"]
        for field in scalars(labels):
            if labels[field]["value"] == "unknown":
                assert not labels[field]["quote"], f"{record['id']} {field}"
        inferred = labels["seniority_inferred"]
        assert bool(inferred["quotes"]) == (inferred["value"] != "unknown")
        for field, quote in quotes(record):
            assert quote, f"{record['id']} {field}"
            assert quote in record["text"] or quote == record.get("company"), f"{record['id']} {field}"
