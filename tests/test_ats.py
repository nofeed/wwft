from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from support.source_mocks import fixture, mock_sources

from wwft import budget, search, sources
from wwft.budget import Budget, RecordingClient
from wwft.packs import Company, load_pack
from wwft.search import SearchFilters, search_jobs
from wwft.sources import RateLimited, SearchQuery, SourceError, normalise_context
from wwft.sources.conformance import check_adapter
from wwft.sources.greenhouse import Greenhouse
from wwft.sources.lever import PAGE_SIZE, Lever
from wwft.sources.workable import Workable

SHOPFULLY = Company(name="ShopFully", ats="greenhouse", slug="shopfully")
MONEYFARM = Company(name="Moneyfarm", ats="workable", slug="moneyfarm")
ELTY = Company(name="Elty", ats="lever", slug="elty", region="global")
GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards/shopfully/jobs"
WORKABLE = "https://apply.workable.com/api/v1/widget/accounts/moneyfarm"


def _ctx(company):
    return normalise_context(Greenhouse.info, SearchQuery(company=company))


@respx.mock
async def test_greenhouse_jobs_read_as_a_page_with_their_own_employer(source_client):
    routes = mock_sources(respx.mock)
    routes["greenhouse_shopfully"].respond(json=fixture("greenhouse_shopfully.json"))
    jobs = await check_adapter(Greenhouse({}, source_client), SearchQuery(company=SHOPFULLY))
    assert routes["greenhouse_shopfully"].calls.last.request.url.params["content"] == "true"
    media = next(job for job in jobs if job.title == "Media Planner Specialist")
    assert (media.company, media.location, str(media.url)) == (
        "Shopfully", "Italy", "https://job-boards.greenhouse.io/shopfully/jobs/8288872",
    )  # fmt: skip
    assert (str(media.posted_at), str(media.updated_at)) == ("2026-11-02", "2026-11-26")
    assert "\n" in media.description and "<" not in media.description and "&lt;" not in media.description


@pytest.mark.parametrize(
    ("location", "mode", "region"),
    [
        ("Remote, United Kingdom", "remote", "Remote, United Kingdom"),
        ("London - Remote", "remote", "London - Remote"),
        ("Remote", "remote", None),
        ("Not remote - London", "unknown", None),
        ("London (hybrid, 2 days remote)", "unknown", None),
        ("Milan (3 days remote)", "unknown", None),
        ("Milan, partially remote", "unknown", None),
        ("Milan (50% remote)", "unknown", None),
        ("London (two days remote)", "unknown", None),
        ("Milan, 2-day remote", "unknown", None),
        ("Semi-remote, Milan", "unknown", None),
        ("Occasional remote - Milan", "unknown", None),
        ("Milan, non-remote", "unknown", None),
        ("Milan, no remote", "unknown", None),
        ("100% remote", "remote", None),
        ("Remote - No. Virginia, US", "remote", "Remote - No. Virginia, US"),
        ("Remote, Paris, no visa sponsorship", "remote", "Remote, Paris, no visa sponsorship"),
        ("London", "unknown", None),
        (None, "unknown", None),
    ],
)
def test_a_greenhouse_location_that_says_remote_sets_the_work_mode(location, mode, region):
    posting = fixture("greenhouse_shopfully.json")["jobs"][0] | {"location": {"name": location}}
    job = Greenhouse({}, None).normalise(posting, _ctx(SHOPFULLY))
    assert (job.remote, job.hiring_region) == (mode, region)


@respx.mock
async def test_greenhouse_get_and_liveness(source_client):
    ctx = _ctx(SHOPFULLY)
    posting = fixture("greenhouse_shopfully.json")["jobs"][0]
    live = respx.get(f"{GREENHOUSE}/{posting['id']}").respond(json=posting)
    respx.get(f"{GREENHOUSE}/1").respond(404)
    adapter = Greenhouse({}, source_client)
    job = adapter.normalise(posting, ctx)
    assert await adapter.get(job.source_id, ctx) == posting
    assert await adapter.is_live(job, ctx) is True and live.called
    gone = job.model_copy(update={"source_id": "1"})
    assert await adapter.get("1", ctx) is None and await adapter.is_live(gone, ctx) is False


@respx.mock
async def test_greenhouse_board_missing_or_rate_limited(source_client):
    respx.get(GREENHOUSE).respond(404)
    adapter = Greenhouse({}, source_client)
    with pytest.raises(SourceError, match="no Greenhouse board"):
        await adapter.search(SearchQuery(company=SHOPFULLY))
    with pytest.raises(SourceError, match="needs a company"):
        await adapter.search(SearchQuery())
    respx.get(GREENHOUSE).respond(429, headers={"Retry-After": "120"})
    with pytest.raises(RateLimited):
        await adapter.search(SearchQuery(company=SHOPFULLY))


@respx.mock
async def test_workable_lists_one_job_per_place_with_unique_ids(source_client):
    routes = mock_sources(respx.mock)
    routes["workable_moneyfarm"].respond(json=fixture("workable_moneyfarm.json"))
    jobs = await check_adapter(Workable({}, source_client), SearchQuery(company=MONEYFARM))
    assert routes["workable_moneyfarm"].calls.last.request.url.params["details"] == "true"
    assert [(j.title, j.location, j.country) for j in jobs] == [
        ("Lead Data Engineer", "Milan, Italy", "IT"),
        ("Lead Data Engineer", "Cagliari, Italy", "IT"),
        ("Operations Team Lead", "London, United Kingdom", "GB"),
    ]
    assert len({j.source_id for j in jobs}) == 3 and jobs[0].source_id.startswith("6BD7278DBA")
    assert (jobs[0].company, jobs[0].employment_type, jobs[0].remote) == ("Moneyfarm", "Full-time", "unknown")
    assert "\n" in jobs[0].description and "<" not in jobs[0].description


@respx.mock
async def test_workable_remote_flag_and_missing_dates_stay_as_stated(source_client):
    posting = fixture("workable_moneyfarm.json")["jobs"][0] | {
        "telecommuting": True,
        "published_on": None,
        "created_at": None,
        "employment_type": "",
        "locations": [],
    }
    respx.get(WORKABLE).respond(json={"name": "Moneyfarm", "jobs": [posting]})
    (job,) = await check_adapter(Workable({}, source_client), SearchQuery(company=MONEYFARM))
    assert (job.remote, job.posted_at, job.employment_type, job.country) == ("remote", None, None, None)


@respx.mock
async def test_workable_get_and_liveness_read_the_board(source_client):
    respx.get(WORKABLE).respond(json=fixture("workable_moneyfarm.json"))
    adapter = Workable({}, source_client)
    ctx = _ctx(MONEYFARM)
    (milan, cagliari, _) = [
        adapter.normalise(raw, ctx) for raw in await adapter.search(SearchQuery(company=MONEYFARM))
    ]
    assert (await adapter.get(cagliari.source_id, ctx))["city"] == "Cagliari"
    assert await adapter.is_live(milan, ctx) is True
    assert await adapter.is_live(milan.model_copy(update={"source_id": "GONE"}), ctx) is False


@respx.mock
async def test_workable_backs_off_on_a_429(source_client):
    respx.get(WORKABLE).respond(429, headers={"Retry-After": "90"})
    with pytest.raises(RateLimited, match="rate limited until 20"):
        await Workable({}, source_client).search(SearchQuery(company=MONEYFARM))
    respx.get(WORKABLE).respond(429)
    with pytest.raises(RateLimited):
        await Workable({}, source_client).search(SearchQuery(company=MONEYFARM))


@respx.mock
async def test_workable_board_missing(source_client):
    respx.get(WORKABLE).respond(404)
    with pytest.raises(SourceError, match="no Workable board"):
        await Workable({}, source_client).search(SearchQuery(company=MONEYFARM))


@respx.mock
async def test_lever_global_board_recorded(source_client):
    respx.get("https://api.lever.co/v0/postings/elty").respond(json=fixture("lever_elty.json"))
    jobs = await check_adapter(Lever({}, source_client), SearchQuery(company=ELTY))
    assert {j.company for j in jobs} == {"Elty"}
    assert all("Salary" not in j.description.splitlines()[0] for j in jobs)


@respx.mock
async def test_lever_get_and_liveness(source_client):
    posting = fixture("lever_elty.json")[0]
    respx.get(f"https://api.lever.co/v0/postings/elty/{posting['id']}").respond(json=posting)
    respx.get("https://api.lever.co/v0/postings/elty/gone").respond(404)
    open_company = ELTY.model_copy(update={"region": None})
    respx.get("https://api.eu.lever.co/v0/postings/elty/gone").respond(404)
    ctx = _ctx(open_company)
    adapter = Lever({}, source_client)
    job = adapter.normalise(posting, ctx)
    assert await adapter.is_live(job, ctx) is True
    assert await adapter.is_live(job.model_copy(update={"source_id": "gone"}), ctx) is False


def _postings(count):
    posting = fixture("lever_elty.json")[0]
    return [posting | {"id": f"p{n}"} for n in range(count)]


@respx.mock
async def test_lever_pages_until_a_short_page(source_client):
    route = respx.get("https://api.lever.co/v0/postings/elty").mock(
        side_effect=lambda request: httpx.Response(
            200, json=_postings(PAGE_SIZE + 5)[int(request.url.params["skip"]) :][:PAGE_SIZE]
        )
    )
    found = await Lever({}, source_client).search(SearchQuery(company=ELTY))
    assert [p["id"] for p in found] == [f"p{n}" for n in range(PAGE_SIZE + 5)]
    assert [c.request.url.params["skip"] for c in route.calls] == ["0", str(PAGE_SIZE)]


@pytest.mark.parametrize(
    "failure", [httpx.ReadTimeout("slow"), TimeoutError(), httpx.Response(429, headers={"Retry-After": "30"})]
)
@respx.mock
async def test_lever_keeps_the_pages_fetched_when_a_later_request_fails(store, failure):
    def page(request):
        if request.url.params["skip"] != "0":
            if isinstance(failure, httpx.Response):
                return failure
            raise failure
        return httpx.Response(200, json=_postings(PAGE_SIZE))

    respx.get("https://api.lever.co/v0/postings/elty").mock(side_effect=page)
    async with httpx.AsyncClient() as http:
        client = RecordingClient(http, Budget(store.conn, "lever", 60), "elty", 10, 20)
        found = await Lever({}, client).search(SearchQuery(company=ELTY))
    assert len(found) == PAGE_SIZE and client.stopped_short


@respx.mock
async def test_lever_reads_three_pages(source_client):
    everything = _postings(2 * PAGE_SIZE + 7)
    route = respx.get("https://api.lever.co/v0/postings/elty").mock(
        side_effect=lambda request: httpx.Response(
            200, json=everything[int(request.url.params["skip"]) :][:PAGE_SIZE]
        )
    )
    found = await Lever({}, source_client).search(SearchQuery(company=ELTY))
    assert found == everything
    assert [c.request.url.params["skip"] for c in route.calls] == ["0", "100", "200"]


@respx.mock
async def test_lever_first_page_timeout_is_a_failure(source_client):
    respx.get("https://api.lever.co/v0/postings/elty").mock(side_effect=TimeoutError)
    with pytest.raises(TimeoutError):
        await Lever({}, source_client).search(SearchQuery(company=ELTY))


@respx.mock
async def test_lever_stops_paging_when_the_budget_runs_out(store):
    route = respx.get("https://api.lever.co/v0/postings/elty").respond(json=_postings(PAGE_SIZE))
    async with httpx.AsyncClient() as http:
        client = RecordingClient(http, Budget(store.conn, "lever", 1), "elty", 10, 20)
        found = await Lever({}, client).search(SearchQuery(company=ELTY))
    assert route.call_count == 1 and len(found) == PAGE_SIZE and client.stopped_short


def test_the_italian_seed_list_names_the_ats_boards():
    boards = {(c.ats, c.slug): c.region for c in load_pack("it").companies}
    assert boards[("lever", "elty")] == "global" and boards[("workable", "aliprofessional")] is None
    assert sum(ats == "workable" for ats, _ in boards) == 19 and ("ashby", "satispay") not in boards


@respx.mock
async def test_a_search_returns_ats_rows_next_to_adzuna_with_the_ats_link(ready):
    routes = mock_sources(respx.mock)
    routes["greenhouse_shopfully"].respond(json=fixture("greenhouse_shopfully.json"))
    routes["workable_moneyfarm"].respond(json=fixture("workable_moneyfarm.json"))
    result = await search_jobs(
        ready,
        SearchFilters(query="engineer", role_families=["backend", "data_engineering"], locations=["Italia"]),
    )
    links = {(s["name"], s["url"]) for job in result["jobs"] for s in job["sources"]}
    assert any(
        n == "Greenhouse" and u.startswith("https://job-boards.greenhouse.io/shopfully/") for n, u in links
    )
    assert any(n == "Workable" and u.startswith("https://apply.workable.com/j/") for n, u in links)
    assert {name for name, _ in links} >= {"Adzuna", "Lever"}
    workable_boards = sum(c.ats == "workable" for c in load_pack("it").companies)
    assert routes["workable"].call_count + routes["workable_moneyfarm"].call_count == workable_boards
    again = await search_jobs(
        ready,
        SearchFilters(query="engineer", role_families=["backend", "data_engineering"], locations=["Italia"]),
    )
    assert routes["workable"].call_count + routes["workable_moneyfarm"].call_count == workable_boards
    assert {s["status"] for s in again["sources"] if s["source"] == "workable"} == {"cached"}


def _workable_board(*postings):
    base = fixture("workable_moneyfarm.json")["jobs"][0]
    return {"name": "Moneyfarm", "jobs": [base | posting for posting in postings]}


@respx.mock
async def test_workable_ids_stay_unique_when_places_repeat_or_are_empty(source_client):
    same = {"shortcode": "AAA", "city": "", "state": "", "country": "Italy"}
    board = _workable_board(
        same, same | {"country": "France"}, same, {"shortcode": "AAA", "city": "", "state": "", "country": ""}
    )
    respx.get(WORKABLE).respond(json=board)
    jobs = await check_adapter(Workable({}, source_client), SearchQuery(company=MONEYFARM))
    ids = [job.source_id for job in jobs]
    assert ids == ["AAA:Italy", "AAA:France", "AAA:Italy#2", "AAA"]
    ctx = _ctx(MONEYFARM)
    for job in jobs:
        assert (await Workable({}, source_client).get(job.source_id, ctx))["listing_id"] == job.source_id


@respx.mock
async def test_a_search_keeps_every_posting_of_one_workable_shortcode(ready):
    mock_sources(respx.mock)
    same = {"shortcode": "AAA", "city": "", "state": "", "title": "Backend Engineer", "country": "Italy"}
    board = _workable_board(same, same | {"country": "France"}, same | {"country": "Spain"})
    respx.get(WORKABLE).respond(json=board)
    await search_jobs(ready, SearchFilters(sources=["workable"]))
    stored = ready.conn.execute("SELECT count(*) FROM job_sources WHERE source = 'workable'").fetchone()[0]
    assert stored == 3


@respx.mock
async def test_workable_created_at_is_never_taken_as_posted(source_client):
    posting = {"published_on": None, "created_at": "2026-11-16T10:00:00Z"}
    respx.get(WORKABLE).respond(json=_workable_board(posting))
    (job,) = await check_adapter(Workable({}, source_client), SearchQuery(company=MONEYFARM))
    assert job.posted_at is None


@respx.mock
async def test_a_greenhouse_job_with_only_updated_at_shows_as_updated_not_posted(ready):
    routes = mock_sources(respx.mock)
    posting = fixture("greenhouse_shopfully.json")["jobs"][0]
    del posting["first_published"]
    posting |= {"title": "Backend Engineer", "location": {"name": "Milano"}}
    routes["greenhouse_shopfully"].respond(json={"jobs": [posting]})
    (row,) = (await search_jobs(ready, SearchFilters(sources=["greenhouse"])))["jobs"]
    assert row["date"] == "updated 2026-11-24"
    assert not {"posted_at", "updated_at", "first_seen_at"} & set(row)


@respx.mock
async def test_a_greenhouse_job_updated_long_ago_is_too_old_for_a_one_week_search(ready):
    routes = mock_sources(respx.mock)
    posting = fixture("greenhouse_shopfully.json")["jobs"][0]
    del posting["first_published"]
    posting |= {
        "title": "Backend Engineer",
        "location": {"name": "Milano"},
        "updated_at": "2025-01-01T09:00:00Z",
    }
    routes["greenhouse_shopfully"].respond(json={"jobs": [posting]})
    result = await search_jobs(ready, SearchFilters(sources=["greenhouse"], posted_within_days=7))
    assert (result["jobs"], result["set_aside"]) == ([], {"more than 7 days old": 1})


@pytest.mark.parametrize("answer", [500, 503])
@respx.mock
async def test_liveness_is_unknown_when_the_board_cannot_say(source_client, answer):
    ctx = _ctx(SHOPFULLY)
    job = Greenhouse({}, source_client).normalise(fixture("greenhouse_shopfully.json")["jobs"][0], ctx)
    respx.get(f"{GREENHOUSE}/{job.source_id}").respond(answer)
    assert await Greenhouse({}, source_client).is_live(job, ctx) is None
    respx.get(WORKABLE).respond(404)
    assert await Workable({}, source_client).is_live(job, _ctx(MONEYFARM)) is None


class _Clock(datetime):
    moment = datetime.now(UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.moment


@respx.mock
async def test_a_429_blocks_the_source_until_its_retry_after_ends(ready, monkeypatch):
    _Clock.moment = datetime.now(UTC)
    for module in (budget, sources, search):
        monkeypatch.setattr(module, "datetime", _Clock)
    routes = mock_sources(respx.mock)
    routes["workable_moneyfarm"].respond(429, headers={"Retry-After": "120"})
    first = await search_jobs(ready, SearchFilters(sources=["workable"]))
    calls = routes["workable"].call_count + routes["workable_moneyfarm"].call_count
    assert calls >= 1 and {"rate_limited"} <= {s["status"] for s in first["sources"]}

    second = await search_jobs(ready, SearchFilters(sources=["workable"]))
    assert routes["workable"].call_count + routes["workable_moneyfarm"].call_count == calls
    assert {s["status"] for s in second["sources"]} == {"rate_limited"}
    until = (_Clock.moment + timedelta(seconds=120)).isoformat(timespec="seconds")
    assert {s["until"] for s in second["sources"]} == {until}

    _Clock.moment += timedelta(seconds=121)
    routes["workable_moneyfarm"].respond(json=fixture("workable_moneyfarm.json"))
    third = await search_jobs(ready, SearchFilters(sources=["workable"]))
    assert {s["status"] for s in third["sources"]} == {"fetched"}


@respx.mock
async def test_workable_ids_do_not_depend_on_the_feed_order(source_client):
    base = {"state": "", "city": ""}
    jobs = [
        base | {"shortcode": "AAA", "country": "Italy"},
        base | {"shortcode": "AAA", "country": "France"},
        base | {"shortcode": "BBB", "country": "Spain"},
    ]
    ids = {}
    for order in (jobs, jobs[::-1]):
        respx.get(WORKABLE).respond(json=_workable_board(*order))
        found = await check_adapter(Workable({}, source_client), SearchQuery(company=MONEYFARM))
        ids[order[0]["country"]] = {j.source_id: j.raw["country"] for j in found}
    assert ids["Italy"] == ids["Spain"] == {"AAA:Italy": "Italy", "AAA:France": "France", "BBB": "Spain"}


@respx.mock
async def test_workable_skips_a_record_without_shortcode_or_title(source_client, caplog):
    board = {"name": "Moneyfarm", "jobs": [{}, {"shortcode": "A"}, {"title": "x"}]}
    board["jobs"].append(fixture("workable_moneyfarm.json")["jobs"][2])
    respx.get(WORKABLE).respond(json=board)
    jobs = await check_adapter(Workable({}, source_client), SearchQuery(company=MONEYFARM))
    assert [j.title for j in jobs] == ["Operations Team Lead"]
    assert "skipped 3 records" in caplog.text


@respx.mock
async def test_liveness_is_unknown_on_a_timeout(source_client):
    ctx = _ctx(SHOPFULLY)
    job = Greenhouse({}, source_client).normalise(fixture("greenhouse_shopfully.json")["jobs"][0], ctx)
    respx.get(f"{GREENHOUSE}/{job.source_id}").mock(side_effect=httpx.ReadTimeout("slow"))
    assert await Greenhouse({}, source_client).is_live(job, ctx) is None
