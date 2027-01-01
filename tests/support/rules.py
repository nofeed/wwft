"""Lane F's rules with nothing set, and a Judge, for tests that build them by hand."""

from dataclasses import replace
from datetime import date

from wwft.eligibility import hiring_places
from wwft.hard_filters import Rules
from wwft.packs import installed_packs
from wwft.packs.localities import Gazetteer
from wwft.pay import ECB_SNAPSHOT, Floors
from wwft.residence import Residence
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


def residence(work_rights=(), places=None):
    """Someone whose market is Italy."""
    packs = installed_packs()
    return Residence(frozenset({"it"}), list(work_rights), places or hiring_places([], {}), Gazetteer(packs))


def judge(filters, work_rights=(), families=(), skills=(), rules=NO_RULES):
    lives = residence(work_rights)
    return Judge(filters, list(families), lives, None, set(skills), date.today(), None, {}, rules)
