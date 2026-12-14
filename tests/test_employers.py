from datetime import date

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError
from support.stored import candidates, context, store_job

from wwft import server
from wwft.applications import TrackApplication, track
from wwft.employers import Resolver, ats_of, employer_stage, set_company, site_name
from wwft.extraction import extract
from wwft.extraction.agency import agency_signals
from wwft.jobs import load_jobs
from wwft.lists import apply_lists
from wwft.messages import Message
from wwft.settings import SettingError, active_packs
from wwft.sources import installed_infos
from wwft.verify import Verification, save

AUT_MIN = "Adecco Italia S.p.A. - Aut. Min. Prot. N. 1100-SG del 26/11/2004."


def _resolve(store, job_id):
    (job,) = load_jobs(store.conn, {job_id})
    return Resolver.load(store.conn, active_packs(store.conn), installed_infos()).resolve(job)


def _adzuna(store, source_id, title="Sviluppatore Backend", company="Bottega Rossi", **fields):
    url = f"https://www.adzuna.it/details/{source_id}"
    return store_job(store, "adzuna", source_id=source_id, url=url, title=title, company=company, **fields)


def test_the_authorisation_line_and_direct_hire_are_agency_signals():
    text = f"Per azienda cliente, inserimento diretto in azienda. {AUT_MIN} Iscrizione all’Albo."
    found = {signal.value: signal.quote for signal in agency_signals(text)}
    assert found == {"authorisation_line": "Aut. Min.", "direct_hire": "inserimento diretto in azienda"}
    assert agency_signals("Contratto a tempo indeterminato, RAL 35.000.") == []
    assert agency_signals("Requisiti: iscrizione all'Albo OPI, laurea in Infermieristica.") == []
    register = agency_signals("Iscritta all'Albo delle Agenzie per il Lavoro.")
    assert [signal.value for signal in register] == ["authorisation_line"]


def test_a_professional_register_is_not_an_agency(in_italy):
    job_id = _adzuna(
        in_italy, "1", company="Ospedale San Raffaele", description="Infermiere. Iscrizione all'Albo OPI."
    )
    employer = _resolve(in_italy, job_id)
    assert (employer.name, employer.agency) == ("Ospedale San Raffaele", None)


def test_an_agency_post_never_gets_an_invented_employer(in_italy):
    job_id = _adzuna(
        in_italy, "1", company="Adecco", description="Per conto di azienda cliente, cerchiamo..."
    )
    employer = _resolve(in_italy, job_id)
    assert (employer.name, employer.confidence, employer.agency) == (None, "unknown", "Adecco")
    assert employer.company() == "client not named"
    assert employer.label().render() == "agency post, employer unknown, via Adecco"


def test_the_authorisation_line_marks_an_unlisted_poster_as_an_agency(in_italy):
    job_id = _adzuna(in_italy, "1", company="Lavoro Facile Srl", description=f"Operaio. {AUT_MIN}")
    employer = _resolve(in_italy, job_id)
    assert (employer.name, employer.agency) == (None, "Lavoro Facile Srl")
    assert employer.how.render().endswith(': "Aut. Min."')
    (job,) = load_jobs(in_italy.conn, {job_id})
    found = extract(job)
    assert (found.employer, found.agency_name.value) == (None, "Lavoro Facile Srl")


@pytest.mark.parametrize(
    ("description", "name", "said"),
    [
        (
            "Inserimento diretto in azienda. Selezioniamo per conto di Acme un analista.",
            "Acme",
            "Agency post by Hays, recruiting for Acme, who hires you directly",
        ),
        (
            "Per azienda cliente, inserimento diretto in azienda.",
            None,
            "recruiting for a client who hires you directly; the ad doesn't name it",
        ),
    ],
)
def test_direct_hire_makes_the_client_the_employer_and_the_agency_the_recruiter(
    in_italy, description, name, said
):
    employer = _resolve(in_italy, _adzuna(in_italy, "1", company="Hays", description=description))
    assert (employer.name, employer.agency) == (name, "Hays") and said in employer.how.render()


def test_a_client_the_agency_names_is_only_likely(in_italy):
    job_id = _adzuna(in_italy, "1", company="Hays", description="Selezioniamo per conto di Acme un analista.")
    employer = _resolve(in_italy, job_id)
    assert (employer.name, employer.confidence) == ("Acme", "likely")
    assert employer.label().render() == "likely: Acme, via Hays"


def test_the_employers_own_ats_board_confirms_it(in_italy):
    job_id = store_job(
        in_italy,
        "lever",
        scope="prima",
        url="https://jobs.eu.lever.co/prima/1",
        title="Backend",
        company="Prima Assicurazioni",
    )
    employer = _resolve(in_italy, job_id)
    assert (employer.name, employer.confidence, employer.label().render()) == (
        "Prima Assicurazioni",
        "confirmed",
        "confirmed",
    )


@pytest.mark.parametrize(
    ("description", "evidence"),
    [
        ("Candidati su https://jobs.lever.co/bottega-rossi/abc.", "its Lever board bottega-rossi"),
        ("Invia il CV a lavoro@bottegarossi.it.", "its domain bottegarossi.it"),
        ("Scopri di più su https://careers.bottega-rossi.it/jobs/1", "its domain careers.bottega-rossi.it"),
    ],
)
def test_an_ats_link_or_the_employers_domain_confirms_it(in_italy, description, evidence):
    employer = _resolve(
        in_italy, _adzuna(in_italy, "1", company="Bottega Rossi S.r.l.", description=description)
    )
    assert employer.confidence == "confirmed" and evidence in employer.how.render()


def test_a_watched_board_whose_slug_differs_from_the_name_confirms_it(in_italy):
    job_id = _adzuna(
        in_italy,
        "1",
        company="SG Company",
        description="Candidati: https://apply.workable.com/sg-company-sb-spa/j/1",
    )
    employer = _resolve(in_italy, job_id)
    assert (
        employer.confidence == "confirmed" and "its Workable board sg-company-sb-spa" in employer.how.render()
    )


def test_a_posted_name_nothing_confirms_is_likely(in_italy):
    employer = _resolve(in_italy, _adzuna(in_italy, "1", description="Vedi https://www.adzuna.it/x"))
    assert (employer.name, employer.confidence, employer.label().render()) == (
        "Bottega Rossi",
        "likely",
        "likely: Bottega Rossi",
    )
    assert "as posted on Adzuna" in employer.how.render()


def test_no_company_is_unknown(in_italy):
    employer = _resolve(in_italy, _adzuna(in_italy, "1", company=None))
    assert (employer.name, employer.company(), employer.label().render()) == (None, None, "employer unknown")


def test_set_company_corrects_the_job_and_every_job_posted_under_that_name(in_italy):
    first = _adzuna(in_italy, "1", company="BR Holding Srl")
    other = _adzuna(in_italy, "2", title="Data Analyst", company="BR Holding")
    result = set_company(in_italy, first, "Bottega Rossi", "confirmed", "the user knows")
    assert result["applies_to"] == "this job and every job posted as BR Holding Srl"
    assert (_resolve(in_italy, first).name, _resolve(in_italy, first).confidence) == (
        "Bottega Rossi",
        "confirmed",
    )
    alias = _resolve(in_italy, other)
    assert (alias.name, alias.confidence) == ("Bottega Rossi", "confirmed")
    assert "your correction for jobs posted as BR Holding" in alias.how.render()


def test_set_company_on_an_agency_post_corrects_only_that_job(in_italy):
    post = _adzuna(in_italy, "1", company="Adecco", description="Per azienda cliente.")
    another = _adzuna(
        in_italy, "2", title="Magazziniere", company="Adecco", description="Per azienda cliente."
    )
    assert (
        set_company(in_italy, post, "Acme", "likely", "named on the phone")["applies_to"] == "this job only"
    )
    assert _resolve(in_italy, post).label().render() == "likely: Acme, via Adecco"
    assert _resolve(in_italy, another).name is None
    with pytest.raises(SettingError, match="no job with id 999"):
        set_company(in_italy, 999, "Acme", "likely", "x")


async def test_an_aggregator_job_found_on_the_employers_ats_board_joins_it(in_italy):
    ats = store_job(
        in_italy,
        "greenhouse",
        scope="bottegarossi",
        title="Sviluppatore Backend",
        company="Bottega Rossi",
        location="Milan",
        description="Il ruolo...",
        url="https://job-boards.greenhouse.io/bottegarossi/jobs/1",
    )
    pointer = _adzuna(in_italy, "1", company="Bottega Rossi S.r.l.", location="Milano, Lombardia")
    elsewhere = _adzuna(in_italy, "2", company="Bottega Rossi", location="Roma")
    out = await employer_stage(
        candidates(in_italy, ats, pointer, elsewhere), context(in_italy, [ats, pointer])
    )
    assert [c.job["id"] for c in out] == [ats, elsewhere]
    assert [item["source"] for item in out[0].job["listings"]] == ["greenhouse", "adzuna"]
    assert out[0].job["description"] == "Il ruolo..."


async def test_an_ats_job_with_no_place_joins_only_a_lone_aggregator_job(in_italy):
    ats = store_job(
        in_italy,
        "greenhouse",
        scope="bottegarossi",
        title="Sviluppatore Backend",
        company="Bottega Rossi",
        url="https://job-boards.greenhouse.io/bottegarossi/jobs/1",
    )
    rome = _adzuna(in_italy, "1", location="Roma")
    turin = _adzuna(in_italy, "2", location="Torino")
    out = await employer_stage(candidates(in_italy, ats, rome, turin), context(in_italy, [ats]))
    assert [c.job["id"] for c in out] == [ats, rome, turin]
    out = await employer_stage(candidates(in_italy, ats, rome), context(in_italy, [ats]))
    assert [c.job["id"] for c in out] == [ats]


async def _listed(store, job_id):
    ctx = context(store, [job_id])
    (shown,) = await apply_lists(await employer_stage(candidates(store, job_id), ctx), ctx)
    return shown


@pytest.mark.parametrize(
    ("company", "ad"),
    [
        (None, "Company: Adecco\nPer azienda cliente."),
        ("Adecco", "Per azienda cliente."),
        ("Adecco S.p.A.", "Per azienda cliente."),
    ],
)
async def test_an_agency_post_with_no_client_is_only_a_possible_duplicate_at_the_agency(
    in_italy, company, ad
):
    adecco = TrackApplication(
        company="Adecco", title="Carrellista", location="Bergamo", applied_at=date(2026, 11, 3)
    )
    track(in_italy, adecco)
    shown = await _listed(
        in_italy,
        _adzuna(in_italy, "1", title="Carrellista", company=company, description=ad, location="Bergamo"),
    )
    assert shown.job["employer"].agency == (company or "Adecco") and shown.set_aside is None
    assert [(flag.code, flag.render()) for flag in shown.flags] == [
        (
            "job.possible_duplicate_agency",
            'Possible duplicate: on 3 Nov you applied to "Carrellista" at Adecco',
        )
    ]


async def test_an_agency_post_in_another_city_is_no_possible_duplicate_at_the_agency(in_italy):
    adecco = TrackApplication(
        company="Adecco", title="Carrellista", location="Bergamo", applied_at=date(2026, 11, 3)
    )
    track(in_italy, adecco)
    ad = "Per azienda cliente."
    job = _adzuna(in_italy, "1", title="Carrellista", company="Adecco", description=ad, location="Brescia")
    shown = await _listed(in_italy, job)
    assert shown.job["employer"].agency == "Adecco" and shown.set_aside is None and shown.flags == []


async def test_an_agency_post_naming_its_client_matches_on_the_client(in_italy):
    ad = "Selezioniamo per conto di Acme un analista."
    track(in_italy, TrackApplication(title="Analista Dati", location="Milano", applied_at=date(2026, 11, 3)))
    shown = await _listed(
        in_italy,
        _adzuna(in_italy, "1", title="Analista Dati", company="Hays", description=ad, location="Milano"),
    )
    assert shown.set_aside is None and [flag.code for flag in shown.flags] == ["job.possible_duplicate"]
    acme = TrackApplication(
        company="Acme", title="Analista Dati", location="Milano", applied_at=date(2026, 11, 5)
    )
    track(in_italy, acme)
    shown = await _listed(
        in_italy,
        _adzuna(in_italy, "2", title="Analista Dati", company="Hays", description=ad, location="Milano"),
    )
    assert shown.set_aside.render().startswith("already applied on 5 Nov")


@pytest.mark.parametrize(
    ("company", "ad"),
    [
        ("Hays", "Selezioniamo per conto di Acme un analista."),
        ("Pot-Pourri | Fashion Home Lifestyle", "Negozio in centro."),
    ],
)
async def test_a_repost_of_a_job_tracked_by_id_is_already_applied_under_its_posted_name(
    in_italy, company, ad
):
    first = _adzuna(in_italy, "1", title="Analista Dati", company=company, description=ad, location="Milano")
    track(in_italy, TrackApplication(job_id=first, applied_at=date(2026, 11, 3)))
    repost = _adzuna(
        in_italy, "2", title="Analista Dati Esperto", company=company, description=ad, location="Milano"
    )
    assert repost != first
    shown = await _listed(in_italy, repost)
    assert shown.set_aside.render() == "already applied on 3 Nov via Adzuna"


CLIENT = "Per conto di un'azienda cliente del settore alimentare di Lodi cerchiamo un Magazziniere."


@pytest.mark.parametrize(
    ("ad", "location", "flagged"),
    [
        (
            "Gi Group seleziona, per conto di azienda cliente del settore alimentare di Lodi, un addetto.",
            "Milano",
            True,
        ),
        ("Per conto di un'azienda cliente del settore metalmeccanico di Brescia cerchiamo.", "Milano", False),
        (CLIENT, "Torino", False),
    ],
)
async def test_an_application_at_another_agency_for_a_client_described_alike_is_a_possible_duplicate(
    in_italy, ad, location, flagged
):
    first = _adzuna(
        in_italy, "1", title="Carrellista", company="Adecco", description=CLIENT, location="Milano"
    )
    track(in_italy, TrackApplication(job_id=first, applied_at=date(2026, 11, 3)))
    other = _adzuna(
        in_italy, "2", title="Carrellista/a", company="Gi Group", description=ad, location=location
    )
    shown = await _listed(in_italy, other)
    assert shown.set_aside is None
    expected = [
        (
            "job.possible_duplicate_agency",
            'Possible duplicate: on 3 Nov you applied to "Carrellista" at Adecco',
        )
    ]
    assert [(flag.code, flag.render()) for flag in shown.flags] == (expected if flagged else [])


async def test_a_client_described_alike_here_is_a_possible_duplicate_past_one_at_the_agency_elsewhere(
    in_italy,
):
    gi = TrackApplication(
        company="Gi Group", title="Carrellista", location="Bergamo", applied_at=date(2026, 11, 2)
    )
    track(in_italy, gi)
    first = _adzuna(
        in_italy, "1", title="Carrellista", company="Adecco", description=CLIENT, location="Milano"
    )
    track(in_italy, TrackApplication(job_id=first, applied_at=date(2026, 11, 3)))
    other = _adzuna(
        in_italy, "2", title="Carrellista", company="Gi Group", description=CLIENT, location="Milano"
    )
    shown = await _listed(in_italy, other)
    assert [flag.render() for flag in shown.flags] == [
        'Possible duplicate: on 3 Nov you applied to "Carrellista" at Adecco'
    ]


async def test_an_agency_post_naming_its_client_is_no_possible_duplicate_of_a_client_described_alike(
    in_italy,
):
    first = _adzuna(
        in_italy, "1", title="Carrellista", company="Adecco", description=CLIENT, location="Milano"
    )
    track(in_italy, TrackApplication(job_id=first, applied_at=date(2026, 11, 3)))
    ad = "Per conto di Acme, azienda del settore alimentare di Lodi, cerchiamo un carrellista."
    other = _adzuna(in_italy, "2", title="Carrellista", company="Gi Group", description=ad, location="Milano")
    shown = await _listed(in_italy, other)
    assert shown.job["employer"].name == "Acme" and shown.flags == []


@pytest.mark.parametrize(
    ("first_ad", "first_location", "title", "location"),
    [
        (CLIENT, "Milano", "Contabile", "Milano"),
        (
            "Per conto di Lodi Alimentare Spa, azienda del settore alimentare di Lodi, cerchiamo.",
            "Milano",
            "Carrellista",
            "Milano",
        ),
        (CLIENT, None, "Carrellista", None),
    ],
)
async def test_no_possible_duplicate_without_a_close_title_an_unnamed_client_or_a_city(
    in_italy, first_ad, first_location, title, location
):
    first = _adzuna(
        in_italy, "1", title="Carrellista", company="Adecco", description=first_ad, location=first_location
    )
    track(in_italy, TrackApplication(job_id=first, applied_at=date(2026, 11, 3)))
    other = _adzuna(in_italy, "2", title=title, company="Gi Group", description=CLIENT, location=location)
    shown = await _listed(in_italy, other)
    assert shown.set_aside is None and shown.flags == []


def test_ricerca_e_selezione_is_only_a_signal_not_a_direct_hire(in_italy):
    ad = "Società di ricerca e selezione, per azienda cliente cerchiamo un tecnico."
    employer = _resolve(in_italy, _adzuna(in_italy, "1", company="Talentia Srl", description=ad))
    assert employer.how.render().startswith("Agency post by Talentia Srl; the ad doesn't name the client")


def test_urls_name_their_ats_and_site():
    assert ats_of("https://inrecruiting.intervieweb.it/acme/jobs/1")[0].name == "inRecruiting"
    assert ats_of("https://jobs.lever.co/acme/1")[1] == "acme"
    assert ats_of("https://acme.it/lavora-con-noi") is None
    assert ats_of("http://169.254.169.254/latest/?boards.greenhouse.io/x") is None
    assert ats_of("https://boards.greenhouse.io.evil.example/x") is None
    assert site_name("https://www.adzuna.it./land/ad/9") == "adzuna"
    assert [site_name(u) for u in ("https://careers.acme.co.uk/x", "acme.it", "localhost")] == [
        "acme",
        "acme",
        "localhost",
    ]


async def test_set_company_and_get_job_over_the_tools(in_italy):
    job_id = _adzuna(in_italy, "1", company="Adecco", description="Per azienda cliente.")
    assert server.get_job(job_id)["employer_confidence"] == "agency post, employer unknown, via Adecco"
    assert server.get_job(job_id)["verification_category"] == "not checked yet"
    save(
        in_italy.conn, job_id, Verification("unverifiable", Message.of("x.y", "none"), [], "2026-12-12T10:00")
    )
    server.set_company(job_id, "Acme", "likely", "the recruiter said so")
    detail = server.get_job(job_id)
    assert (detail["company"], detail["employer_confidence"]) == ("Acme", "likely: Acme, via Adecco")
    assert (detail["verification_category"], detail["verification_method"]) == (
        "Unverifiable",
        "none, checked 12 Dec",
    )
    assert detail["verification_explanation"].startswith("Employer set by you: Acme")
    with pytest.raises(ToolError, match="no job with id 999"):
        server.set_company(999, "Acme")


async def test_set_company_refuses_an_empty_name(ready):
    job_id = _adzuna(ready, "1")
    async with Client(server.build_server()) as client:
        refused = await client.call_tool("set_company", {"job_id": job_id, "company": " "})
        named = await client.call_tool("set_company", {"job_id": job_id, "company": "Acme"})
    assert refused.is_error and "company" in refused.content[0].text and not named.is_error
