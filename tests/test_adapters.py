from datetime import date

import httpx
import pytest
import respx
from support.source_mocks import fixture, mock_sources

from wwft.jobs import tag_work_mode
from wwft.packs import Company, WorkModePhrases, italy
from wwft.sources import REMOTE_SCOPE, Job, SearchQuery, SourceError, html_to_text
from wwft.sources.adzuna import Adzuna
from wwft.sources.arbeitnow import Arbeitnow
from wwft.sources.conformance import check_adapter
from wwft.sources.lever import Lever
from wwft.sources.remotive import Remotive

KEYS = {"app_id": "test-id", "app_key": "test-key"}
PRIMA = Company(name="Prima Assicurazioni", ats="lever", slug="prima")


async def _search(adapter_cls, query, keys=None):
    async with httpx.AsyncClient() as client:
        return await check_adapter(adapter_cls(keys or {}, client), query)


@respx.mock
async def test_adzuna():
    routes = mock_sources(respx.mock)
    jobs = await _search(Adzuna, SearchQuery(keywords=["backend"], country="it", posted_within_days=7), KEYS)
    params = routes["adzuna"].calls.last.request.url.params
    assert (params["what_or"], params["max_days_old"], params["app_key"]) == ("backend", "7", "test-key")
    first = jobs[0]
    assert (first.title, first.company, first.location, first.remote) == (
        "Senior Backend Engineer", "Acme Italia", "Milano", "unknown",
    )  # fmt: skip
    assert str(first.url).startswith("https://www.adzuna.it/")
    assert (first.salary_min, first.currency, first.posted_at) == (50000, "EUR", date(2026, 11, 20))
    assert jobs[1].currency is None


@respx.mock
async def test_adzuna_uses_the_free_text_query_first():
    routes = mock_sources(respx.mock)
    await _search(Adzuna, SearchQuery(query="golang", keywords=["backend"], country="it"), KEYS)
    params = routes["adzuna"].calls.last.request.url.params
    assert params["what"] == "golang" and "what_or" not in params


@respx.mock
async def test_adzuna_leaves_what_a_listing_does_not_state_empty():
    respx.get("https://api.adzuna.com/v1/api/jobs/it/search/1").respond(json=fixture("adzuna_it_gaps.json"))
    bare, predicted = await _search(Adzuna, SearchQuery(country="it"), KEYS)
    assert (bare.company, bare.salary_min, bare.currency, bare.posted_at, bare.employment_type) == (
        None, None, None, None, None,
    )  # fmt: skip
    assert (predicted.company, predicted.salary_min, predicted.salary_max, predicted.currency) == (
        "Esempio Salute S.r.l.", None, None, None,
    )  # fmt: skip


async def test_adzuna_refuses_an_uncovered_country():
    async with httpx.AsyncClient() as client:
        with pytest.raises(SourceError):
            await Adzuna(KEYS, client).search(SearchQuery(country="jp"))


@respx.mock
async def test_remotive_keeps_the_stated_hiring_region():
    mock_sources(respx.mock)
    jobs = await _search(Remotive, SearchQuery(country=REMOTE_SCOPE))
    assert [(j.hiring_region, j.remote) for j in jobs] == [
        ("Europe, EMEA", "remote"), ("USA Only", "remote"), (None, "remote"),
    ]  # fmt: skip
    assert jobs[0].company == "RemoteCo"
    assert jobs[0].description == "Build APIs & services."


@respx.mock
async def test_arbeitnow_pages_and_keeps_only_remote_jobs_for_the_remote_market():
    routes = mock_sources(respx.mock)
    remote = await _search(Arbeitnow, SearchQuery(country=REMOTE_SCOPE))
    assert routes["arbeitnow"].call_count == 2
    assert [(j.source_id, j.hiring_region) for j in remote] == [
        ("backend-remote-1", None),
        ("platform-remote-2", "Worldwide"),
    ]
    assert len(await _search(Arbeitnow, SearchQuery(country="de"))) == 3


@respx.mock
async def test_lever_falls_back_to_the_eu_host():
    routes = mock_sources(respx.mock)
    jobs = await _search(Lever, SearchQuery(company=PRIMA))
    assert routes["lever_prima_global"].called and routes["lever_prima_eu"].called
    assert (jobs[0].company, jobs[0].remote, jobs[0].salary_max) == ("Prima Assicurazioni", "hybrid", 70000)


@respx.mock
async def test_lever_uses_the_recorded_region_only():
    routes = mock_sources(respx.mock)
    await _search(Lever, SearchQuery(company=PRIMA.model_copy(update={"region": "eu"})))
    assert routes["lever_prima_eu"].called and not routes["lever_prima_global"].called


@respx.mock
async def test_lever_board_not_found():
    respx.get(url__regex=r"https://api(\.eu)?\.lever\.co/v0/postings/ghost").respond(404)
    async with httpx.AsyncClient() as client:
        with pytest.raises(SourceError, match="no Lever board"):
            await Lever({}, client).search(
                SearchQuery(company=Company(name="Ghost", ats="lever", slug="ghost"))
            )
        with pytest.raises(SourceError, match="needs a company"):
            await Lever({}, client).search(SearchQuery())


@pytest.mark.parametrize(
    ("text", "mode", "evidence"),
    [
        ("Full remote role", "remote", "full remote"),
        ("Lavoro da remoto", "remote", "lavoro da remoto"),
        ("Ibrido, Milano", "hybrid", "ibrido"),
        ("Smart working 2 giorni", "hybrid", "smart working"),
        ("Lavoro agile", "hybrid", "lavoro agile"),
        ("100% smart working", "remote", "100% smart working"),
        ("Full smart working", "remote", "full smart working"),
        ("Milano", "unknown", None),
    ],
)
def test_work_mode_only_from_explicit_wording(text, mode, evidence):
    job = Job(source="x", source_id="1", url="https://x.example/1", title="Job", description=text)
    tagged = tag_work_mode(job, italy().work_mode_phrases)
    assert (tagged.remote, tagged.remote_evidence) == (mode, evidence)


def test_a_work_mode_from_the_source_is_kept():
    job = Job(source="x", source_id="1", url="https://x.example/1", title="Remote", remote="onsite")
    assert tag_work_mode(job, WorkModePhrases(remote=["remote"])).remote == "onsite"


def test_html_to_text():
    assert html_to_text("<p>A &amp; <b>B</b></p>") == "A & B"
