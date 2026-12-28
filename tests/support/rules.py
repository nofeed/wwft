"""Lane F's rules with nothing set, and a Judge, for tests that build them by hand."""

from dataclasses import replace
from datetime import date

from wwft.eligibility import hiring_places
from wwft.hard_filters import Rules
from wwft.packs import load_pack
from wwft.packs.localities import Gazetteer
from wwft.pay import ECB_SNAPSHOT, Floors
from wwft.search import Judge

NO_FLOORS = Floors(
    salary=None, part_time=None, day_rate=None, tolerance_pct=0.0, assume_gross=True, rates=ECB_SNAPSHOT
)
NO_RULES = Rules(
    floors=NO_FLOORS,
    excluded_seniority=frozenset(),
    excluded_contract_types=frozenset(),
    excluded_stack=frozenset(),
    excluded_families=[],
    spoken=None,
    hidden_ad_languages=frozenset(),
    hide_evergreen=False,
)


def floors(**changes):
    return replace(NO_FLOORS, **changes)


def rules(**changes):
    return replace(NO_RULES, **changes)


def judge(filters, work_rights=(), families=(), skills=(), rules=NO_RULES):
    places = hiring_places([], {})
    return Judge(
        filters,
        list(families),
        list(work_rights),
        places,
        None,
        set(skills),
        date.today(),
        None,
        {},
        rules,
        {"it"},
        Gazetteer([load_pack("it")]),
    )
