from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from support.stored_jobs import candidates, context, store_job

from wwft.budget import record_fetch
from wwft.db import now
from wwft.employers import employer_stage
from wwft.settings import set_setting
from wwft.verify import stored, verify_stage

PAGES = Path(__file__).parent / "fixtures" / "pages"
SITE = "https://www.bottegarossi.it"
JOB_PAGE = f"{SITE}/lavora-con-noi/sviluppatore-backend"


def _page(name):
    return (PAGES / f"{name}.html").read_text(encoding="utf-8")


def _found(store, description, source_id="1", **fields):
    """A job an aggregator found; its ad links to whatever `description` names."""
    values = {"title": "Sviluppatore Backend", "company": "Bottega Rossi", "location": "Milano"} | fields
    return store_job(
        store,
        "arbeitnow",
        scope="remote",
        source_id=source_id,
        url=f"https://www.arbeitnow.com/jobs/{source_id}",
        description=description,
        **values,
    )


async def _verify(store, *ids, **filters):
    ctx = context(store, ids, **filters)
    return await verify_stage(await employer_stage(candidates(store, *ids), ctx), ctx)


@pytest.mark.parametrize(
    ("response", "category", "said"),
    [
        (
            httpx.Response(200, html=_page("open")),
            "Verified by page check",
            "shows the job and a way to apply",
        ),
        (httpx.Response(200, html=_page("no_apply")), "Likely open", "shows the job but no way to apply"),
        (httpx.Response(200, html=_page("javascript")), "Unverifiable", "it may load with JavaScript"),
        (httpx.Response(403), "Unverifiable", "couldn't be read (HTTP 403)"),
    ],
)
@respx.mock
async def test_the_page_check_reads_the_employers_own_page(in_italy, response, category, said):
    route = respx.get(JOB_PAGE).mock(return_value=response)
    job_id = _found(in_italy, f"Candidati su {JOB_PAGE}")
    (shown,) = await _verify(in_italy, job_id)
    found = shown.job["verification"]
    assert (found.label(), shown.set_aside) == (category, None)
    assert said in found.explanation() and route.call_count == 1
    assert found.explanation().startswith("Employer Bottega Rossi confirmed: the ad links to its domain")


@pytest.mark.parametrize(
    ("response", "said"),
    [
        (httpx.Response(404), "HTTP 404"),
        (httpx.Response(410), "HTTP 410"),
        (
            httpx.Response(200, html=_page("closed")),
            'says the job is closed: "posizione non piu disponibile"',
        ),
    ],
)
@respx.mock
async def test_a_page_gone_or_saying_closed_sets_the_job_aside(in_italy, response, said):
    respx.get(JOB_PAGE).mock(return_value=response)
    (closed,) = await _verify(in_italy, _found(in_italy, f"Candidati su {JOB_PAGE}"))
    assert closed.set_aside.render() == "closed"
    assert said in closed.job["verification"].explanation()
    assert "ask to see it anyway" in closed.job["verification"].explanation()


@respx.mock
async def test_a_redirect_to_the_careers_page_means_closed(in_italy):
    respx.get(JOB_PAGE).mock(return_value=httpx.Response(302, headers={"Location": f"{SITE}/lavora-con-noi"}))
    respx.get(f"{SITE}/lavora-con-noi").mock(return_value=httpx.Response(200, html=_page("careers")))
    (closed,) = await _verify(in_italy, _found(in_italy, f"Candidati su {JOB_PAGE}"))
    assert closed.set_aside.render() == "closed"
    assert "a general careers page" in closed.job["verification"].explanation()


@respx.mock
async def test_an_ats_with_no_public_api_is_named(in_italy):
    page = "https://bottegarossi.intervieweb.it/annunci/1"
    respx.get(page).mock(return_value=httpx.Response(200, html=_page("javascript")))
    (shown,) = await _verify(in_italy, _found(in_italy, f"Candidati: {page}"))
    assert "ATS: inRecruiting, no public API." in shown.job["verification"].explanation()


@respx.mock  # no route: any request would fail the test
async def test_no_adzuna_page_is_ever_fetched(in_italy):
    pointer = store_job(
        in_italy,
        "adzuna",
        source_id="9",
        url="https://www.adzuna.it/land/ad/9?se=x",
        title="Magazziniere",
        company="Bottega Rossi",
    )
    linked = _found(in_italy, "Dettagli: https://www.adzuna.it/details/9 e https://adzuna.com/land/ad/9")
    shown = await _verify(in_italy, pointer, linked)
    assert [c.job["verification"].label() for c in shown] == ["Unverifiable"] * 2
    assert "No ATS board or employer page links to it." in shown[0].job["verification"].explanation()


@respx.mock
async def test_a_job_in_its_boards_latest_fetch_is_verified_without_a_request(in_italy):
    job_id = store_job(
        in_italy,
        "greenhouse",
        scope="bottegarossi",
        title="Backend",
        company="Bottega Rossi",
        url="https://job-boards.greenhouse.io/bottegarossi/jobs/7",
        source_id="7",
    )
    (shown,) = await _verify(in_italy, job_id)
    found = shown.job["verification"]
    assert (found.label(), found.method.render()) == ("Verified by ATS API", "Greenhouse API")
    assert "in the open list of Greenhouse board bottegarossi" in found.explanation()


@respx.mock
async def test_a_job_its_board_no_longer_lists_is_closed(in_italy):
    set_setting(in_italy, "sources.companies", ["greenhouse:bottegarossi"], "user")
    old = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    job_id = store_job(
        in_italy,
        "greenhouse",
        scope="bottegarossi",
        seen_at=old,
        title="Backend",
        company="Bottega Rossi",
        url="https://job-boards.greenhouse.io/bottegarossi/jobs/7",
        source_id="7",
    )
    record_fetch(in_italy.conn, "greenhouse", "bottegarossi", "ok", now())
    respx.get("https://boards-api.greenhouse.io/v1/boards/bottegarossi/jobs/7").respond(404)
    (closed,) = await _verify(in_italy, job_id)
    assert closed.set_aside.render() == "closed"
    assert "Greenhouse board bottegarossi no longer lists it." in closed.job["verification"].explanation()


@respx.mock
async def test_only_the_top_n_are_checked_and_a_recent_check_is_reused(in_italy):
    set_setting(in_italy, "verify.top_n", 1, "user")
    route = respx.get(JOB_PAGE).mock(return_value=httpx.Response(200, html=_page("open")))
    first = _found(in_italy, f"Candidati su {JOB_PAGE}")
    second = _found(in_italy, "Nessun link.", source_id="2", title="Magazziniere")
    shown = await _verify(in_italy, first, second)
    assert [c.job["verification"] is None for c in shown] == [False, True]
    assert stored(in_italy.conn, {second}) == {}
    again = await _verify(in_italy, second, first)  # now second is the top one; first keeps its check
    assert [c.job["id"] for c in again] == [first, second] and route.call_count == 1
    assert stored(in_italy.conn, {second})[second].label() == "Unverifiable"


@respx.mock
async def test_min_verification_sets_weaker_and_unchecked_jobs_aside(in_italy):
    set_setting(in_italy, "verify.top_n", 1, "user")
    respx.get(JOB_PAGE).mock(return_value=httpx.Response(200, html=_page("javascript")))
    weak = _found(in_italy, f"Candidati su {JOB_PAGE}")
    unchecked = _found(in_italy, "Nessun link.", source_id="2", title="Magazziniere")
    assert [c.set_aside for c in await _verify(in_italy, weak, unchecked)] == [None, None]
    aside = await _verify(in_italy, weak, unchecked, min_verification="likely_open")
    assert [c.set_aside.render() for c in aside] == ["below your minimum verification"] * 2
    set_setting(in_italy, "min_verification", "verified_page", "user")
    assert all(c.set_aside for c in await _verify(in_italy, weak))


@respx.mock
async def test_a_job_no_source_lists_any_more_or_long_past_is_probably_closed(in_italy):
    stale = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    unseen = _found(in_italy, "Nessun link.", seen_at=stale)
    old = _found(
        in_italy,
        "Nessun link.",
        source_id="2",
        title="Magazziniere",
        posted_at=date.today() - timedelta(days=100),
    )
    shown = await _verify(in_italy, unseen, old)
    assert [c.set_aside.render() for c in shown] == ["probably closed"] * 2
    assert "No source has listed it since" in shown[0].job["verification"].explanation()
    assert "is long past" in shown[1].job["verification"].explanation()


async def test_recruiter_copies_for_other_countries_are_one_job(in_italy):
    copies = [
        _found(
            in_italy,
            "Nessun link.",
            source_id=str(n),
            company="Jobgether",
            remote="remote",
            location=place,
            title="Data Engineer",
        )
        for n, place in enumerate(("Italy", "Spain"))
    ]
    set_setting(in_italy, "verify.top_n", 0, "user")
    (one,) = await _verify(in_italy, *copies)
    assert len(one.job["listings"]) == 2
