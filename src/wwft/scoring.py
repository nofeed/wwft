"""The `score` pipeline stage: every candidate's match score, the ranking, and below_match_threshold."""

import asyncio
import sqlite3
from typing import Any

from wwft import embeddings, rank
from wwft.contracts import ReasonCode, SearchFilters
from wwft.messages import Message
from wwft.packs import MarketPack, RoleFamily, with_subfamilies
from wwft.packs.localities import Gazetteer
from wwft.pipeline import Candidate, PipelineContext
from wwft.resume import latest_resume_text
from wwft.settings import Store, current

ITALIAN_IMPLIED = f"job.{ReasonCode.ITALIAN_LIKELY_REQUIRED}"


def weights_name(remote: str | None) -> str:
    """The weight set a remote preference picks; onsite and hybrid share one (16)."""
    return "ranking.weights.onsite" if remote in ("onsite", "hybrid") else "ranking.weights.remote"


def commute(
    conn: sqlite3.Connection, locations: list[str] | None, packs: list[MarketPack]
) -> rank.Commute | None:
    """Only with location.max_commute_km and locations set, and one of them found in the gazetteer."""
    max_km = current(conn, "location.max_commute_km")
    if max_km is None or not locations:
        return None
    gazetteer = Gazetteer(packs)
    places = [found for where in locations if (found := gazetteer.locate(where))]
    return rank.Commute(gazetteer, places, max_km) if places else None


def profile(
    conn: sqlite3.Connection, filters: SearchFilters, mine: set[str], near: rank.Commute | None
) -> rank.Profile:
    spoken = current(conn, "spoken_languages")
    floor = (
        None if filters.salary_min is None else {"amount": filters.salary_min, "currency": filters.currency}
    )
    return rank.Profile(
        weights=current(conn, weights_name(filters.remote)),
        skills=frozenset(mine),
        preferred_stack=current(conn, "preferred_stack") or [],
        remote=filters.remote,
        spoken=None if spoken is None else {item["language"]: item["level"] for item in spoken},
        salary_floor=floor,
        part_time_floor=current(conn, "part_time_floor"),
        floor_tolerance_pct=current(conn, "salary.floor_tolerance_pct"),
        commute=near,
    )


async def _semantic(
    store: Store, kept: list[dict[str, Any]], wanted: list[RoleFamily]
) -> tuple[dict[int, float], dict[str, str]]:
    """Closeness to your resume and, by title, to your own role families: cosine, below 0 counted as 0.

    An absolute scale, so a job scores the same alone (match_job) as among other results.

    Titles alone place a job in a family far better than title plus description, where the opening
    boilerplate drowns the role (tested on 213 real titles: 12 of 14 labelled ones right versus 1).
    """
    name = current(store.conn, "ranking.embedding_model")
    text = latest_resume_text(store)
    if name == embeddings.OFF or not text or not kept:
        return {}, {"model": name, "semantic": "off" if name == embeddings.OFF else "no resume or no jobs"}
    try:
        resume = await asyncio.to_thread(embeddings.resume_vector, name, store.paths.cache_dir, text)
        vectors = await embeddings.job_vectors(store.conn, name, store.paths.cache_dir, kept)
        family_fit = await asyncio.to_thread(_family_fit, store, name, kept, wanted)
    except embeddings.MODEL_ERRORS as exc:
        return {}, {"model": name, "semantic": f"unavailable ({type(exc).__name__}): keyword skills only"}
    resume_fit = {job_id: max(0.0, float(vector @ resume)) for job_id, vector in vectors.items()}
    if not family_fit:
        return resume_fit, {"model": name, "semantic": "on"}
    return {job_id: (fit + family_fit[job_id]) / 2 for job_id, fit in resume_fit.items()}, {
        "model": name,
        "semantic": "on, with role-family fit",
    }


def _family_fit(
    store: Store, name: str, kept: list[dict[str, Any]], wanted: list[RoleFamily]
) -> dict[int, float]:
    if not wanted:
        return {}
    family_vectors = embeddings.encode(
        name, store.paths.cache_dir, [embeddings.family_text(f, name) for f in wanted]
    )
    passage = embeddings.passage_prefix(name)
    titles = embeddings.encode(name, store.paths.cache_dir, [passage + job["title"] for job in kept])
    closest = (titles @ family_vectors.T).max(axis=1)
    return {job["id"]: max(0.0, float(fit)) for job, fit in zip(kept, closest, strict=True)}


async def score_stage(candidates: list[Candidate], ctx: PipelineContext) -> list[Candidate]:
    """Scores every candidate, set aside or not, the same way; only the ones shown are ranked: by score,
    newest first among equal scores."""
    passed = [c for c in candidates if not c.set_aside]
    wanted_ids = with_subfamilies(ctx.filters.role_families or [], ctx.families)
    wanted = [family for family in ctx.families if family.id in wanted_ids]
    semantic, ctx.ranking = await _semantic(ctx.store, [c.job for c in candidates], wanted)
    ctx.ranking["weights"] = weights_name(ctx.filters.remote)
    mine = profile(ctx.store.conn, ctx.filters, ctx.judge.skills, ctx.judge.commute)
    for c in candidates:
        implied = {dict(flag.values)["language"] for flag in c.flags if flag.code == ITALIAN_IMPLIED}
        c.score = rank.score(c.job, mine, semantic.get(c.job["id"]), implied)
    passed.sort(key=lambda c: c.score["score"], reverse=True)
    floor = ctx.filters.min_match
    for c in passed:
        if floor is not None and c.score["score"] < floor:
            c.set_aside = Message.of("job.below_match_threshold", "match below {floor}", floor=floor)
    return [c for c in passed if not c.set_aside] + [c for c in candidates if c.set_aside]
