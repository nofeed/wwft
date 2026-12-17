"""The search pipeline: fixed, ordered stages; a lane fills one by registering a function."""

from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from wwft.contracts import ResultRow, SearchFilters
from wwft.messages import Message
from wwft.packs import RoleFamily
from wwft.settings import Store
from wwft.sources import SourceInfo

if TYPE_CHECKING:
    from wwft.search import Judge


@dataclass
class Candidate:
    # Stages only extend set_aside (the deciding reason first, then any other) and flags.
    job: dict[str, Any]
    flags: list[Message] = field(default_factory=list)
    set_aside: list[Message] = field(default_factory=list)
    score: dict[str, Any] = field(default_factory=dict)
    row: ResultRow | None = None


@dataclass
class PipelineContext:
    store: Store
    filters: SearchFilters
    ids: set[int]
    judge: "Judge"
    families: list[RoleFamily]
    sources: dict[str, SourceInfo]  # every installed source by id
    ranking: dict[str, str] = field(default_factory=dict)  # what the score stage reports about itself


Stage = Callable[[list[Candidate], PipelineContext], Awaitable[list[Candidate]]]

# The order is fixed here; the owner of each stage is in the lane brief (01e).
STAGE_ORDER = ("normalise", "employer", "extract", "lists", "filters", "score", "verify", "present")


async def pass_through(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    return candidates


# To extend a core stage, wrap it: `STAGES[name] = wrapper(STAGES[name])`, after the core one is registered.
# A wrapper sets a job aside only with a C0 code from contracts.SET_ASIDE_CODES (`job.<code>`).
STAGES: dict[str, Stage] = dict.fromkeys(STAGE_ORDER, pass_through)


def stage(name: str) -> Callable[[Stage], Stage]:
    """Register a function as the stage `name`, in place of its pass-through; a stage registers once."""

    def register(function: Stage) -> Stage:
        if name not in STAGES:
            raise KeyError(f"no pipeline stage {name!r}; the stages are {', '.join(STAGE_ORDER)}")
        if STAGES[name] is not pass_through:
            raise ValueError(f"pipeline stage {name!r} is already registered")
        STAGES[name] = function
        return function

    return register


async def run(ctx: PipelineContext, names: tuple[str, ...] = STAGE_ORDER) -> list[Candidate]:
    candidates: list[Candidate] = []
    for name in names:
        candidates = await STAGES[name](candidates, ctx)
    return candidates


def set_aside_counts(candidates: list[Candidate]) -> Counter[Message]:
    """Jobs per deciding reason."""
    return Counter(c.set_aside[0] for c in candidates if c.set_aside)
