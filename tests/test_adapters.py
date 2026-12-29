import asyncio
import inspect
import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import respx
from support.source_mocks import fixture, mock_sources

from wwft.budget import Budget, RecordingClient
from wwft.jobs import city, tag_work_mode
from wwft.packs import Company, WorkModePhrases, load_pack
from wwft.sources import (
    REMOTE_SCOPE,
    Job,
    NormaliseContext,
    RateLimited,
    SearchQuery,
    SourceError,
    adzuna,
    arbeitnow,
    html_to_text,
    jooble,
    lever,
    normalise_context,
    remotive,
)
from wwft.sources.adzuna import Adzuna
from wwft.sources.arbeitnow import Arbeitnow
from wwft.sources.conformance import check_adapter
from wwft.sources.jooble import Jooble
from wwft.sources.lever import Lever
from wwft.sources.remotive import Remotive

KEYS = {"app_id": "test-id", "app_key": "test-key"}
PRIMA = Company(name="Prima Assicurazioni", ats="lever", slug="prima")


async def _search(client, adapter_cls, query, keys=None):
    return await check_adapter(adapter_cls(keys or {}, client), query)


@respx.mock
async def test_adzuna(source_client):
    routes = mock_sources(respx.mock)
    jobs = await _search(
        source_client, Adzuna, SearchQuery(keywords=["backend"], country="it", posted_within_days=7), KEYS
    )
    params = routes["adzuna"].calls.last.request.url.params
    assert (params["what_or"], params["max_days_old"], params["app_key"]) == ("backend", "7", "test-key")
    first = jobs[0]
    assert (first.title, first.company, first.location, first.remote) == (
        "Senior Backend Engineer, ibrido", "Acme Italia", "Milano", "unknown",
    )  # fmt: skip
    assert first.description == ""  # a pointer: the API snippet is not kept
    assert str(first.url).startswith("https://www.adzuna.it/")
    assert (first.salary_min, first.currency, first.posted_at) == (50000, "EUR", date(2026, 11, 20))
    assert first.pay_period == "unknown"
    assert jobs[1].currency is None


@respx.mock
async def test_adzuna_uses_the_free_text_query_first(source_client):
    routes = mock_sources(respx.mock)
    await _search(
        source_client, Adzuna, SearchQuery(query="golang", keywords=["backend"], country="it"), KEYS
    )
    params = routes["adzuna"].calls.last.request.url.params
    assert params["what"] == "golang" and "what_or" not in params


@respx.mock
async def test_adzuna_what_or_holds_only_single_words_in_one_call(source_client):
    routes = mock_sources(respx.mock)
    families = {family.id: family for family in load_pack("it").role_families}
    keywords = [word for name in ("platform", "customer_service") for word in families[name].keywords]
    await _search(source_client, Adzuna, SearchQuery(keywords=keywords, country="it"), KEYS)
    assert routes["adzuna"].call_count == 1
    sent = routes["adzuna"].calls.last.request.url.params["what_or"].split()
    assert sent == [word for word in keywords if " " not in word]
    assert {"devops", "sre", "helpdesk"} <= set(sent)


@respx.mock
async def test_adzuna_sends_no_what_or_when_no_keyword_is_a_single_word(source_client):
    routes = mock_sources(respx.mock)
    await _search(source_client, Adzuna, SearchQuery(keywords=["customer care"], country="it"), KEYS)
    assert "what_or" not in routes["adzuna"].calls.last.request.url.params


def test_every_italian_family_has_a_single_word_keyword():
    bare = [f.id for f in load_pack("it").role_families if not any(" " not in word for word in f.keywords)]
    assert bare == []


@respx.mock
async def test_adzuna_leaves_what_a_listing_does_not_state_empty(source_client):
    respx.get("https://api.adzuna.com/v1/api/jobs/it/search/1").respond(json=fixture("adzuna_it_gaps.json"))
    bare, predicted = await _search(source_client, Adzuna, SearchQuery(country="it"), KEYS)
    assert (bare.company, bare.salary_min, bare.currency, bare.posted_at, bare.employment_type) == (
        None, None, None, None, None,
    )  # fmt: skip
    assert bare.country is None  # the country searched is not one the ad states
    assert (predicted.company, predicted.salary_min, predicted.salary_max, predicted.currency) == (
        "Esempio Salute S.r.l.", None, None, None,
    )  # fmt: skip


@respx.mock
async def test_jooble_sends_one_request_and_keeps_pointers(source_client):
    routes = mock_sources(respx.mock)
    query = SearchQuery(query="backend", keywords=["sviluppatore"], locations=["Milano"], country="it")
    found, bare = await _search(source_client, Jooble, query, {"key": "test-key"})
    assert routes["jooble"].call_count == 1
    body = json.loads(routes["jooble"].calls.last.request.content)
    assert body == {"keywords": "backend", "location": "Milano", "ResultOnPage": 50}
    assert (found.source_id, found.title, found.company, found.location, found.country) == (
        "-4410000000000000001", "Sviluppatore Backend Python", "Esempio Software S.r.l.", "Milano, Lombardia",
        None,  # the country searched is not one the ad states
    )  # fmt: skip
    assert (found.description, found.salary_min, found.salary_max) == ("", 35000, 45000)
    assert (found.currency, found.pay_period, bare.salary_min) == ("EUR", "unknown", None)
    assert (found.employment_type, found.posted_at) == ("Tempo pieno", date(2026, 12, 15))
    assert str(found.url) == "https://it.jooble.org/desc/-4410000000000000001"
    assert (bare.company, bare.employment_type) == (None, None)


@pytest.mark.parametrize(
    ("pay", "expected"),
    [
        ("35.000 € - 45.000 €", (35000, 45000, "unknown")),
        ("1.800 € al mese", (1800, 1800, "month")),
        ("RAL 40.000 €", (40000, 40000, "year")),
        ("€ 25 all'ora", (None, None, "unknown")),
        ("2.000 € netti al mese", (None, None, "unknown")),
        ("1.800 € netti", (None, None, "unknown")),
        ("2.500 € freelance", (None, None, "unknown")),
    ],
)
def test_jooble_pay_keeps_the_unit_its_text_states(source_client, pay, expected):
    raw = fixture("jooble_it.json")["jobs"][0] | {"salary": pay}
    ctx = NormaliseContext(SearchQuery(country="it"))
    job = Jooble({"key": "test-key"}, source_client).normalise(raw, ctx)
    assert (job.salary_min, job.salary_max, job.pay_period) == expected


@respx.mock
async def test_jooble_asks_the_whole_country_for_several_places(source_client):
    routes = mock_sources(respx.mock)
    query = SearchQuery(
        keywords=["backend", "devops"], locations=["Milano", "Torino"], country="it", limit=100
    )
    await _search(source_client, Jooble, query, {"key": "test-key"})
    body = json.loads(routes["jooble"].calls.last.request.content)
    assert body == {"keywords": "backend, devops", "location": "", "ResultOnPage": 100}


@respx.mock
@pytest.mark.parametrize(
    ("adapter_cls", "route", "keys"),
    [(Adzuna, "adzuna", KEYS), (Arbeitnow, "arbeitnow", {}), (Jooble, "jooble", {"key": "test-key"}),
     (Remotive, "remotive", {})],
)  # fmt: skip
async def test_a_429_is_rate_limited(source_client, adapter_cls, route, keys):
    mock_sources(respx.mock)[route].mock(side_effect=None, return_value=httpx.Response(429))
    with pytest.raises(RateLimited):
        await adapter_cls(keys, source_client).search(SearchQuery(country="it"))


@respx.mock
async def test_remotive_keeps_the_stated_hiring_region(source_client):
    mock_sources(respx.mock)
    jobs = await _search(source_client, Remotive, SearchQuery(country=REMOTE_SCOPE))
    assert [(j.hiring_region, j.remote) for j in jobs] == [
        ("Europe, EMEA", "remote"), ("USA Only", "remote"), (None, "remote"),
    ]  # fmt: skip
    assert jobs[0].company == "RemoteCo"
    assert jobs[0].description == "Build APIs & services."


@respx.mock
async def test_arbeitnow_pages_and_keeps_only_remote_jobs_for_the_remote_market(source_client):
    routes = mock_sources(respx.mock)
    remote = await _search(source_client, Arbeitnow, SearchQuery(country=REMOTE_SCOPE))
    assert routes["arbeitnow"].call_count == 2
    assert [(j.source_id, j.hiring_region, j.country) for j in remote] == [
        ("backend-remote-1", None, None),
        ("platform-remote-2", None, None),  # "Worldwide" in the location field restricts nothing
    ]
    every = await _search(source_client, Arbeitnow, SearchQuery(country="de"))
    assert [j.country for j in every] == [None, "GB", None]  # named by the ad's closing link


@respx.mock
async def test_lever_falls_back_to_the_eu_host(source_client):
    routes = mock_sources(respx.mock)
    jobs = await _search(source_client, Lever, SearchQuery(company=PRIMA))
    assert routes["lever_prima_global"].called and routes["lever_prima_eu"].called
    assert (jobs[0].company, jobs[0].remote, jobs[0].salary_max) == ("Prima Assicurazioni", "hybrid", 70000)


@respx.mock
async def test_lever_uses_the_recorded_region_only(source_client):
    routes = mock_sources(respx.mock)
    await _search(source_client, Lever, SearchQuery(company=PRIMA.model_copy(update={"region": "eu"})))
    assert routes["lever_prima_eu"].called and not routes["lever_prima_global"].called


@pytest.mark.parametrize(("workplace", "location"), [("remote", "Madrid · Milan"), ("hybrid", "Madrid")])
def test_a_remote_lever_job_names_every_location(workplace, location):
    raw = fixture("lever_prima.json")[0] | {
        "workplaceType": workplace, "categories": {"location": "Madrid", "allLocations": ["Milan", "Madrid"]},
    }  # fmt: skip
    ctx = normalise_context(Lever.info, SearchQuery(company=PRIMA))
    job = Lever({}, None).normalise(raw, ctx)
    assert (job.location, city(job.location)) == (location, "madrid")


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
        ("Full remote role", "remote", ["full remote"]),
        ("Lavoro da remoto", "remote", ["lavoro da remoto", "da remoto"]),
        ("Ibrido, Milano", "hybrid", ["ibrido"]),
        ("Smart working", "remote", ["smart working"]),
        ("Smartworking", "remote", ["smartworking"]),
        ("Lavoro agile", "remote", ["lavoro agile"]),
        ("100% smart working", "remote", ["100% smart working", "smart working"]),
        ("Full smart working", "remote", ["full smart working", "smart working"]),
        ("Smart working 2 giorni", "hybrid", ["smart working", "2 giorni"]),
        ("Smart working al 50%", "hybrid", ["smart working", "50%"]),
        ("Due giorni di smart working", "hybrid", ["due giorni", "smart working"]),
        ("Smart working al 100%", "remote", ["smart working", "smart working al 100%"]),
        ("Smart working 5 giorni su 5", "remote", ["smart working", "5 giorni su 5"]),
        ("Smart working 2/3 gg", "hybrid", ["smart working", "2/3 gg"]),
        ("Smart working, bonus fino al 120%", "remote", ["smart working"]),
        # A phrase may span a line break; any other line break ends a sentence.
        ("Offriamo smart\nworking", "remote", ["smart working"]),
        ("Smart\nWorking", "remote", ["smart working"]),
        ("Smart-\nworking 2 giorni", "hybrid", ["smartworking", "2 giorni"]),
        ("Benefit:\nsmart working\ndue giorni di ferie extra", "remote", ["smart working"]),
        ("Non è previsto lo smart working", "unknown", None),
        ("Milano", "unknown", None),
        ("Orario: lavoro in sede", "unknown", None),
        # Hybrid wins over remote wording.
        ("Modalità di lavoro ibrida: 2 giorni da remoto", "hybrid", ["ibrida", "2 giorni", "da remoto"]),
        ("Hybrid role, remote first culture", "hybrid", ["hybrid", "remote first"]),
        (
            "Smart working: possibilità di lavoro da remoto",
            "remote",
            ["smart working", "lavoro da remoto", "da remoto"],
        ),
        # Whole words only.
        ("Ibridazione dei dati", "unknown", None),
    ],
)
def test_work_mode_only_from_explicit_wording(text, mode, evidence):
    job = Job(source="x", source_id="1", url="https://x.example/1", title="Job", description=text)
    tagged = tag_work_mode(job, load_pack("it").work_mode_phrases)
    assert (tagged.remote, tagged.remote_evidence) == (mode, evidence)


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("Smart working: 2 giorni a settimana", "hybrid"),
        ("Smart working 2/3 gg", "hybrid"),
        ("Smart working 2gg", "hybrid"),
        ("Due giorni di smart working", "hybrid"),
        ("Lavoro agile 2 giorni", "hybrid"),
        ("Lavoro da remoto 2 giorni", "hybrid"),
        ("Smart working al 50%", "hybrid"),
        ("Smart working 3 su 5", "hybrid"),
        ("3 giorni a settimana in smart working", "hybrid"),
        ("Alcuni giorni di smart working", "hybrid"),
        ("Smart working parziale", "hybrid"),
        ("Parzialmente in remoto", "hybrid"),
        ("Smartworking un giorno a settimana", "hybrid"),
        ("Full smart working, 2 giorni in sede", "hybrid"),
        ("Smart working", "remote"),
        ("In remoto", "remote"),
        ("Possibilità di smart working", "remote"),
        ("Smart working occasionale", "remote"),
        ("Offriamo smart working e un buono pasto", "remote"),
        ("100% smart working", "remote"),
        ("Smart working al 100%", "remote"),
        ("Smart working 5 giorni su 5", "remote"),
        # A bare number is no share.
        ("RAL 30-35k, smart working", "remote"),
        ("Smart working dopo 6 mesi di prova", "remote"),
        ("Cerchiamo 2 giornalisti in smart working", "remote"),
        ("Contratto a tempo parziale", "unknown"),
        # A share counts within 5 words of the remote word, either side, in its sentence.
        ("Smart working previsto per tutti i colleghi 2 giorni", "hybrid"),
        ("Smart working previsto per tutti i nostri colleghi 2 giorni", "remote"),
        ("2 giorni a settimana sono in smart working", "hybrid"),
        ("Smart working. Sede: Milano, 2 giorni di formazione", "remote"),
        # A negation just before says nothing; one after, or past a clause, leaves it remote.
        ("Non è previsto lo smart working", "unknown"),
        ("Smart working non previsto", "remote"),
        ("Se non hai esperienza, offriamo smart working", "remote"),
        ("Non serve esperienza pregressa nel settore: smart working", "remote"),
        ("Ibrido", "hybrid"),
        ("Orario: lavoro in sede", "unknown"),
        ("Smart working una volta al mese", "hybrid"),
        ("Smart working due volte a\nsettimana", "hybrid"),
        # A choice of home, office and hybrid, the last joined by an "or" word, is remote.
        ("Scegli se lavorare in sede, da casa oppure in forma ibrida", "remote"),
        ("Ibrido: 3 giorni da casa o in ufficio", "hybrid"),
        ("Da casa o in ufficio", "unknown"),
        ("Da casa, in ufficio e in modalità ibrida", "hybrid"),
        ("Da casa, in ufficio, in modalità ibrida.", "hybrid"),
        ("Da casa, con flessibilità totale e orari liberi, in ufficio o in modalità ibrida.", "hybrid"),
        ("In ufficio, in sede o in modalità ibrida.", "hybrid"),
        # No choice: a negated home option, a hybrid lead-in, or a share in the sentence.
        ("Non si lavora da casa, ma in ufficio o in modalità ibrida.", "hybrid"),
        ("Escluso il lavoro da casa, in ufficio o in modalità ibrida a scelta.", "hybrid"),
        ("In modalità ibrida: da casa o in ufficio a scelta.", "hybrid"),
        ("Modalità ibrida, in ufficio o da casa secondo calendario.", "hybrid"),
        ("Modalità ibrida, 2 giorni da casa o in ufficio a scelta.", "hybrid"),
        ("Lavoro in sede, da casa o ibrido 2 giorni a settimana.", "hybrid"),
        ("Da casa, in ufficio o in modalità ibrida, 2 giorni in sede.", "hybrid"),
        # A share far from the list is about something else.
        (
            "Da casa, in ufficio o in modalità ibrida e ogni anno puoi anche passare 30 giorni all'estero.",
            "remote",
        ),
    ],
)
def test_a_remote_word_is_hybrid_with_a_share_near_it(text, mode):
    job = Job(source="x", source_id="1", url="https://x.example/1", title="Job", description=text)
    assert tag_work_mode(job, load_pack("it").work_mode_phrases).remote == mode


def test_the_title_is_its_own_sentence():
    job = Job(
        source="x",
        source_id="1",
        url="https://x.example/1",
        title="Developer in smart working",
        description="due giorni di formazione iniziale",
    )
    assert tag_work_mode(job, load_pack("it").work_mode_phrases).remote == "remote"


def test_hybrid_words_at_the_start_of_a_remote_phrase_are_remote():
    job = Job(
        source="x", source_id="1", url="https://x.example/1", title="Job", description="Hybrid remote team"
    )
    tagged = tag_work_mode(job, WorkModePhrases(remote=["hybrid remote"], hybrid=["hybrid"]))
    assert (tagged.remote, tagged.remote_evidence) == ("remote", ["hybrid remote"])


def test_a_work_mode_from_the_source_is_kept():
    job = Job(source="x", source_id="1", url="https://x.example/1", title="Remote", remote="onsite")
    assert tag_work_mode(job, WorkModePhrases(remote=["remote"])).remote == "onsite"


def test_html_to_text():
    assert html_to_text("<p>A &amp; <b>B</b></p>") == "A & B"


@respx.mock
async def test_adzuna_drops_a_predicted_salary_given_as_a_number(source_client):
    gaps = fixture("adzuna_it_gaps.json")
    gaps["results"][1]["salary_is_predicted"] = 1
    respx.get("https://api.adzuna.com/v1/api/jobs/it/search/1").respond(json=gaps)
    _, predicted = await _search(source_client, Adzuna, SearchQuery(country="it"), KEYS)
    assert (predicted.salary_min, predicted.salary_max) == (None, None)


@respx.mock
async def test_lever_keeps_yearly_and_monthly_pay_with_their_period(source_client):
    posting = fixture("lever_prima.json")[0]
    hourly = posting | {
        "id": "h1",
        "salaryRange": {"min": 30, "max": 40, "currency": "EUR", "interval": "per-hour-wage"},
    }
    monthly = hourly | {"id": "m1", "salaryRange": hourly["salaryRange"] | {"interval": "per-month-salary"}}
    respx.get("https://api.eu.lever.co/v0/postings/prima").respond(json=[posting, hourly, monthly])
    yearly, by_hour, by_month = await _search(
        source_client, Lever, SearchQuery(company=PRIMA.model_copy(update={"region": "eu"}))
    )
    assert (yearly.salary_min, yearly.currency, yearly.pay_period) == (55000, "EUR", "year")
    assert (by_hour.salary_min, by_hour.salary_max, by_hour.currency) == (None, None, None)
    assert (by_month.salary_min, by_month.currency, by_month.pay_period) == (30, "EUR", "month")


@respx.mock
async def test_a_remote_lever_job_states_a_region_only_when_it_says_so(source_client):
    posting = fixture("lever_prima.json")[0] | {"workplaceType": "remote"}
    office = posting | {"categories": posting["categories"] | {"location": "London, United Kingdom"}}
    stated = [posting | {"id": text, "categories": posting["categories"] | {"location": text}}
              for text in ("Remote - UK", "UK only", "Remote")]  # fmt: skip
    respx.get("https://api.eu.lever.co/v0/postings/prima").respond(json=[office, *stated])
    found = await _search(
        source_client, Lever, SearchQuery(company=PRIMA.model_copy(update={"region": "eu"}))
    )
    assert [job.hiring_region for job in found] == [None, "Remote - UK", "UK only", None]


@respx.mock
async def test_arbeitnow_stops_paging_when_the_budget_runs_out(store):
    routes = mock_sources(respx.mock)
    async with httpx.AsyncClient() as http:
        client = RecordingClient(http, Budget(store.conn, "arbeitnow", 1), "remote", 10, 20)
        remote = await Arbeitnow({}, client).search(SearchQuery(country=REMOTE_SCOPE))
    assert routes["arbeitnow"].call_count == 1 and client.stopped_short
    assert [item["slug"] for item in remote] == ["backend-remote-1"]
    sent = store.conn.execute("SELECT status FROM source_fetches WHERE kind = 'request'").fetchall()
    assert [row[0] for row in sent] == ["200"]


def test_adapters_reach_the_network_only_through_their_client():
    for module in (adzuna, arbeitnow, jooble, lever, remotive):
        assert "httpx" not in inspect.getsource(module), module.__name__


def test_a_lever_listing_keeps_its_lists_and_closing_text(source_client):
    raw = fixture("lever_prima.json")[0] | {
        "descriptionPlain": "Build things.",
        "lists": [{"text": "What you'll do", "content": "<li>Ship <b>APIs</b></li><li>Review code</li>"}],
        "additionalPlain": "We hire everyone.",
    }
    job = Lever({}, source_client).normalise(raw, NormaliseContext(SearchQuery(company=PRIMA)))
    assert job.description == "Build things.\nWhat you'll do\n- Ship APIs\n- Review code\nWe hire everyone."


@respx.mock
async def test_a_request_in_flight_counts_against_the_budget(store):
    async def slow(request):
        await asyncio.sleep(0.05)
        return httpx.Response(200, json={})

    respx.get("https://example.test/").mock(side_effect=slow)
    async with httpx.AsyncClient() as http:
        client = RecordingClient(http, Budget(store.conn, "arbeitnow", 1), "remote", 10, 20)
        first, second = await asyncio.gather(
            client.get("https://example.test/"), client.get("https://example.test/"), return_exceptions=True
        )
    assert isinstance(first, httpx.Response) and isinstance(second, RateLimited)


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("slow"), TimeoutError()])
@respx.mock
async def test_a_timed_out_request_raises_timeout_error_and_marks_the_client_stopped_short(store, failure):
    respx.get("https://example.test/").mock(side_effect=failure)
    async with httpx.AsyncClient() as http:
        client = RecordingClient(http, Budget(store.conn, "test", 60), "test", 10, 20)
        assert not client.stopped_short
        with pytest.raises(TimeoutError):
            await client.get("https://example.test/")
    assert client.stopped_short


@respx.mock
async def test_a_429_marks_the_client_stopped_short_and_blocks_the_budget(store):
    respx.get("https://example.test/").respond(429, headers={"Retry-After": "300"})
    budget = Budget(store.conn, "test", 60)
    async with httpx.AsyncClient() as http:
        client = RecordingClient(http, budget, "test", 10, 20)
        await client.get("https://example.test/")
        assert client.stopped_short and budget.left() == 0
        assert 295 < (budget.next_slot() - datetime.now(UTC)).total_seconds() <= 300
        with pytest.raises(RateLimited):
            await client.get("https://example.test/")
    assert Budget(store.conn, "other", 60).left() == 60


def _log_block(store, status, at=None):
    with store.conn:
        store.conn.execute(
            "INSERT INTO source_fetches (source, scope, kind, status, at) VALUES ('t', 's', 'request', ?, ?)",
            (status, at or datetime.now(UTC).isoformat(timespec="microseconds")),
        )


@pytest.mark.parametrize(
    ("status", "seconds"),
    [
        ("blocked:garbage", 0),
        ("blocked:", 0),
        ("blocked:2999-01-01T00:00:00", 0),  # no zone
        ("blocked:9999-12-31T00:00:00+00:00", 3600),  # past the cap: the cap
        ("blocked:2000-01-01T00:00:00+00:00", 0),  # over
    ],
)
def test_a_blocked_time_is_read_defensively(store, status, seconds):
    _log_block(store, status)
    budget = Budget(store.conn, "t", 60)
    assert budget.left() == (0 if seconds else 60)
    assert abs((budget.next_slot() - datetime.now(UTC)).total_seconds() - seconds) < 5


def test_the_longest_block_decides_and_old_ones_are_not_read(store):
    now = datetime.now(UTC)
    _log_block(store, "blocked:" + (now + timedelta(seconds=30)).isoformat())
    _log_block(store, "blocked:" + (now + timedelta(seconds=300)).isoformat())
    old = (now - timedelta(hours=2)).isoformat(timespec="microseconds")
    _log_block(store, "blocked:" + (now + timedelta(seconds=900)).isoformat(), old)
    assert 295 < (Budget(store.conn, "t", 60).next_slot() - now).total_seconds() <= 300
