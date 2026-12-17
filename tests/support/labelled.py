"""Score ML1 extraction against the labelled listing sets: per-field precision, recall and unknown rate."""

import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_args

from wwft.claims import normalize
from wwft.companies import legal_forms, normalize_company
from wwft.extraction import Extraction, extract
from wwft.extraction.models import ContractType
from wwft.jobs import phrase_work_mode
from wwft.packs import load_pack, load_packs
from wwft.skills import canonical

DIR = Path(__file__).parent.parent / "fixtures" / "labelled"
PUBLIC = DIR / "listings.jsonl"
LEGAL_FORMS = legal_forms(load_packs(["it"])) | {"se"}
SCALARS = (
    "salary", "seniority_stated", "seniority_inferred", "min_experience_years", "ad_language",
    "working_time", "employer", "agency_name", "reserved_category", "evergreen",
)  # fmt: skip
SALARY_PARTS = ("min", "max", "currency", "period", "ral", "includes_variable")
# Scored apart from the amount, from the salary label: its basis, payments a year and the target beside it.
PAY_DETAILS = ("pay_basis", "payments_per_year", "target_pay")
# Scored per value too: the filters act on one value at a time.
EACH_VALUE = {"seniority_stated", "working_time", "reserved_category"}
# reserved_category and evergreen are labelled only on the records that state them: a record without the
# label states none.
UNSTATED = {"value": "unknown", "quote": None}
WORK_MODE_PHRASES = load_pack("it").work_mode_phrases
# Pass bar 11: the fewest positives a value needs in the Italian part to be measured, with the precision
# target (R2: below either, a filter on it only flags).
MEASURED_PRECISION = 0.95
PASS_BAR = {
    "salary": 20,
    **{f"contract_type.{value}": 5 for value in get_args(ContractType)},
    "working_time.part_time": 5,
    "reserved_category": 5,
    "reserved_category.open_also": 5,
    "evergreen": 5,
    "work_mode.hybrid": 10,
    "work_mode.remote": 10,
}


def load(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def job_of(record: dict[str, Any]) -> dict[str, Any]:
    """The record as the pipeline hands it over: title, the rest of the text as description, company."""
    title, _, description = record["text"].partition("\n")
    return {
        "title": title,
        "company": record["company"],
        "description": description,
        "country": record.get("country"),
    }


@dataclass
class Counts:
    right: int = 0
    wrong: int = 0  # said something the label does not have
    missed: int = 0  # the label has a value and the extraction said nothing, or something else
    both_unknown: int = 0
    silent: int = 0
    listings: int = 0
    mistakes: list[str] = field(default_factory=list)

    @property
    def said(self) -> int:
        return self.right + self.wrong

    @property
    def labelled(self) -> int:
        return self.right + self.missed

    @property
    def precision(self) -> float | None:
        return self.right / self.said if self.said else None

    @property
    def recall(self) -> float | None:
        return self.right / self.labelled if self.labelled else None

    @property
    def unknown_rate(self) -> float:
        """Share of listings the extraction said nothing for (meaningful for one-value fields)."""
        return self.silent / self.listings if self.listings else 0.0

    def add(self, record_id: str, said: Any, label: Any) -> None:
        self.listings += 1
        self.silent += said is None
        if said is None and label is None:
            self.both_unknown += 1
        elif said == label:
            self.right += 1
        else:
            self.wrong += said is not None
            self.missed += label is not None
            self.mistakes.append(f"{record_id}: said {said!r}, label {label!r}")


def company_key(name: str) -> str:
    """A company by its name alone: legal form, spacing and punctuation do not tell two companies apart."""
    return re.sub(r"[^a-z0-9]", "", normalize_company(name, LEGAL_FORMS))


def _said_detail(name: str, found: Extraction) -> Any:
    pay = found.salary
    if name == "target_pay":
        return found.target_pay and (found.target_pay.min, found.target_pay.max)
    if pay is None:
        return None
    if name == "pay_basis":
        return pay.pay_basis and (pay.pay_basis, pay.pay_basis_assumed)
    return pay.payments_per_year and pay.payments_per_year.value


def _labelled_detail(name: str, salary: dict[str, Any]) -> Any:
    if name == "target_pay":
        target = salary.get("target")
        return target and (target["value"]["min"], target["value"]["max"])
    value = salary["value"]
    if value == "unknown":
        return None
    if name == "pay_basis":
        return value["pay_basis"] and (value["pay_basis"], value["pay_basis_assumed"])
    return value["payments_per_year"]


def _said(name: str, found: Extraction) -> Any:
    item = getattr(found, name)
    if not item:
        return None
    if name == "salary":
        return tuple(getattr(item, part) for part in SALARY_PARTS)
    return company_key(item.value) if name in {"employer", "agency_name"} else item.value


def _labelled(name: str, labels: dict[str, Any]) -> Any:
    value = labels.get(name, UNSTATED)["value"]
    if value == "unknown":
        return None
    if name == "salary":
        return tuple(value[part] for part in SALARY_PARTS)
    return company_key(value) if name in {"employer", "agency_name"} else value


def _entries(
    found: Extraction, labels: dict[str, Any], name: str, attribute: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """{entry key: attribute} the extraction and the label give for skills or spoken languages."""
    if name == "skills":
        return (
            {canonical(s.name): getattr(s, attribute) for s in found.skills},
            {canonical(s["name"]): s[attribute] for s in labels["skills"]},
        )
    return (
        {normalize(s.language): getattr(s, attribute) for s in found.spoken_languages},
        {normalize(s["language"]): s[attribute] for s in labels["spoken_languages"]},
    )


def _score_values(
    counts: dict[str, Counts], name: str, record_id: str, found: Extraction, labels: dict[str, Any]
) -> None:
    """Per value of a list field: found or not, overall and for each value alone. A record without the
    label (compliance, T19; practical and certificates, T15) states none."""
    said = {item.value for item in getattr(found, name)}
    label = {entry["value"] for entry in labels.get(name, [])}
    for value in sorted(said | label):
        for key in (name, f"{name}.{value}"):
            counts[key].add(record_id, value if value in said else None, value if value in label else None)


def _score_each(counts: dict[str, Counts], name: str, record_id: str, said: Any, label: Any) -> None:
    """Each value of a one-value field alone, as a filter on that value acts on it."""
    for value in {said, label} - {None}:
        counts[f"{name}.{value}"].add(
            record_id, value if said == value else None, value if label == value else None
        )


def _work_mode(record: dict[str, Any]) -> str | None:
    """The work mode explicit wording states, as the store tags a job its source gives none for."""
    job = job_of(record)
    mode, _ = phrase_work_mode(job["title"], job["description"], WORK_MODE_PHRASES)
    return None if mode == "unknown" else mode


def _score_entries(
    counts: dict[str, Counts], record_id: str, found: Extraction, labels: dict[str, Any]
) -> None:
    """Per entry: found or not; for the entries both name, the marker; the `required` ones alone; and each
    spoken language's level, a level said for a language the label lacks counting as wrong."""
    for name, attribute, marker in (
        ("skills", "requirement", "requirement"),
        ("spoken_languages", "required", "marker"),
    ):
        said, label = _entries(found, labels, name, attribute)
        for key in said.keys() | label.keys():
            counts[name].add(record_id, key if key in said else None, key if key in label else None)
        for key in said.keys() & label.keys():
            counts[f"{name}.{marker}"].add(record_id, said[key], label[key])
        for key in said.keys() | label.keys():
            counts[f"{name}.required"].add(
                record_id,
                key if said.get(key) == "required" else None,
                key if label.get(key) == "required" else None,
            )
    said, label = _entries(found, labels, "spoken_languages", "level")
    for key in said.keys() | label.keys():
        counts["spoken_languages.level"].add(record_id, said.get(key), label.get(key))


def evaluate(records: list[dict[str, Any]]) -> tuple[dict[str, Counts], float]:
    counts: dict[str, Counts] = defaultdict(Counts)
    started = time.perf_counter()
    found = [extract(job_of(record)) for record in records]
    milliseconds = (time.perf_counter() - started) * 1000 / len(records)
    for record, result in zip(records, found, strict=True):
        for name in SCALARS:
            said, label = _said(name, result), _labelled(name, record["labels"])
            counts[name].add(record["id"], said, label)
            if name in EACH_VALUE:
                _score_each(counts, name, record["id"], said, label)
        if record.get("language") == "IT":  # work mode is labelled on the Italian ads only
            said, label = _work_mode(record), _labelled("work_mode", record["labels"])
            counts["work_mode"].add(record["id"], said, label)
            _score_each(counts, "work_mode", record["id"], said, label)
        for name in ("contract_type", "compliance", "practical", "certificates"):
            _score_values(counts, name, record["id"], result, record["labels"])
        for name in PAY_DETAILS:
            said, label = _said_detail(name, result), _labelled_detail(name, record["labels"]["salary"])
            counts[name].add(record["id"], said, label)
        _score_entries(counts, record["id"], result, record["labels"])
    return counts, milliseconds


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def measured(counts: dict[str, Counts], minimums: dict[str, int]) -> set[str]:
    """The values with their minimum of labels and the precision target; reserved_category needs open-also
    measured too (pass bar 11 asks for both)."""
    done = {
        name
        for name, minimum in minimums.items()
        if (c := counts.get(name, Counts())).labelled >= minimum and (c.precision or 0) >= MEASURED_PRECISION
    }
    return done if "reserved_category.open_also" in done else done - {"reserved_category"}


def report(
    title: str,
    counts: dict[str, Counts],
    milliseconds: float,
    *,
    mistakes: bool = False,
    pass_bar: bool = False,
) -> str:
    """Per field: precision, recall and counts; with pass_bar, each pass-bar value's minimum and status."""
    done = measured(counts, PASS_BAR) if pass_bar else set()
    lines = [f"{title}: {milliseconds:.2f} ms per listing"]
    lines.append(
        f"{'field':28}{'precision':>10}{'recall':>8}{'said':>6}{'labelled':>9}{'unknown':>9}"
        f"{'minimum':>9}  status"
    )
    for name in [*counts, *(PASS_BAR.keys() - counts.keys() if pass_bar else [])]:
        c = counts.get(name, Counts())
        minimum = PASS_BAR.get(name) if pass_bar else None
        status = "" if minimum is None else "measured" if name in done else "not measured"
        lines.append(
            f"{name:28}{_percent(c.precision):>10}{_percent(c.recall):>8}{c.said:6}{c.labelled:9}"
            f"{_percent(c.unknown_rate) if name in SCALARS else 'n/a':>9}{minimum or '':>9}  {status}"
        )
        lines += [f"    {m}" for m in c.mistakes if mistakes]
    return "\n".join(lines)
