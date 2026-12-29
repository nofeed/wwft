import gzip
import socket
import time
import zlib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpcore
import httpx
import pytest
import respx
from support.stored import candidates, context, store_job

from wwft import pages, verify
from wwft.budget import record_fetch
from wwft.db import now
from wwft.employers import employer_stage, set_company
from wwft.messages import Message
from wwft.settings import set_setting
from wwft.verify import PAGE_BYTES, Verification, save, stored, verify_stage

pytestmark = pytest.mark.usefixtures("offline_dns")
REAL_GETADDRINFO = socket.getaddrinfo  # taken before offline_dns replaces it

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


def _explained(candidate):
    return candidate.job["verification"].explanation(candidate.job["employer"])


async def _checked(store, link=JOB_PAGE):
    (shown,) = await _verify(store, _found(store, f"Candidati su {link}"))
    return shown, _explained(shown)


@pytest.mark.parametrize(
    ("response", "category", "said"),
    [
        (
            httpx.Response(200, html=_page("open")),
            "Verified by page check",
            "shows the job and a way to apply",
        ),
        (
            httpx.Response(200, html=_page("no_apply")),
            "Likely open",
            "shows the job but no way to apply. Open the link to confirm it yourself.",
        ),
        (httpx.Response(200, html=_page("terms")), "Likely open", "shows the job but no way to apply"),
        (httpx.Response(200, html=_page("javascript")), "Unverifiable", "it may load with JavaScript"),
        (
            httpx.Response(200, html="<h1>Sviluppatore</h1><a>Candidati</a>"),
            "Unverifiable",
            "isn't in its text",
        ),
        (httpx.Response(403), "Unverifiable", "couldn't be read (HTTP 403)"),
    ],
)
@respx.mock
async def test_the_page_check_reads_the_employers_own_page(in_italy, response, category, said):
    route = respx.get(JOB_PAGE).mock(return_value=response)
    shown, explained = await _checked(in_italy)
    assert (shown.job["verification"].label(), shown.set_aside) == (category, [])
    assert said in explained and route.call_count == 1
    assert explained.startswith("Employer Bottega Rossi confirmed: the ad links to its domain")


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
    closed, explained = await _checked(in_italy)
    assert closed.set_aside[0].render() == "closed"
    assert said in explained and "ask to see it anyway" in explained


@respx.mock
async def test_a_redirect_on_the_employers_site_to_a_page_without_the_job_means_closed(in_italy):
    respx.get(JOB_PAGE).respond(302, headers={"Location": "/lavora-con-noi"})
    respx.get(f"{SITE}/lavora-con-noi").respond(200, html=_page("careers"))
    closed, explained = await _checked(in_italy)
    assert closed.set_aside[0].render() == "closed"
    assert f"sends you to {SITE}/lavora-con-noi, a page without the job" in explained


@respx.mock
async def test_a_redirect_to_a_page_with_the_job_is_read_and_named(in_italy):
    moved = f"{SITE}/jobs?id=sviluppatore-backend"
    respx.get(JOB_PAGE).respond(301, headers={"Location": moved})
    respx.get(moved).respond(200, html=_page("open"))
    shown, explained = await _checked(in_italy)
    assert shown.job["verification"].category == "verified_page"
    assert f"Page {moved} shows the job" in explained


@pytest.mark.parametrize("page", ["careers", "open"])
@respx.mock
async def test_a_page_on_another_site_neither_closes_nor_verifies_the_job(in_italy, page):
    respx.get(JOB_PAGE).respond(302, headers={"Location": "https://jobs.example.org/x"})
    respx.get("https://jobs.example.org/x").respond(200, html=_page(page))
    shown, explained = await _checked(in_italy)
    assert (shown.set_aside, shown.job["verification"].category) == ([], "unverifiable")
    assert "Page https://jobs.example.org/x is not the employer's own page." in explained


@pytest.mark.parametrize(
    ("ats", "category"),
    [
        ("https://apply.workable.com/bottegarossi/j/1", "verified_page"),
        ("https://job-boards.eu.greenhouse.io/bottegarossi/jobs/1", "verified_page"),
        ("https://jobs.lever.co/othercorp/abc", "unverifiable"),
    ],
)
@respx.mock
async def test_only_the_employers_own_ats_board_elsewhere_counts(in_italy, ats, category):
    respx.get(JOB_PAGE).respond(302, headers={"Location": ats})
    respx.get(ats).respond(200, html=_page("open"))
    shown, _ = await _checked(in_italy)
    assert shown.job["verification"].category == category


@respx.mock
async def test_a_redirect_from_www_to_the_bare_host_without_the_job_means_closed(in_italy):
    respx.get(JOB_PAGE).respond(302, headers={"Location": "https://bottegarossi.it/lavora-con-noi"})
    respx.get("https://bottegarossi.it/lavora-con-noi").respond(200, html=_page("careers"))
    closed, _ = await _checked(in_italy)
    assert closed.set_aside[0].render() == "closed"


@respx.mock
async def test_a_redirect_back_to_the_same_page_without_the_job_means_closed(in_italy):
    respx.get(JOB_PAGE).side_effect = [
        httpx.Response(302, headers={"Location": JOB_PAGE, "Set-Cookie": "seen=1"}),
        httpx.Response(200, html=_page("careers")),
    ]
    closed, _ = await _checked(in_italy)
    assert closed.set_aside[0].render() == "closed"


@respx.mock  # no route: the host name can't even be encoded, so nothing is sent
async def test_a_host_name_with_an_empty_label_leaves_the_job_unverifiable(in_italy, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    shown, explained = await _checked(in_italy, "https://www..bottegarossi.it/lavora-con-noi/x")
    assert shown.job["verification"].category == "unverifiable" and "couldn't be read (Unicode" in explained


@respx.mock  # no route: the lookup never ends in time
async def test_a_slow_name_lookup_times_the_check_out(in_italy, monkeypatch):
    monkeypatch.setattr(verify, "CHECK_SECONDS", 0.1)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: time.sleep(1))
    shown, explained = await _checked(in_italy)
    assert (
        shown.job["verification"].category == "unverifiable"
        and "couldn't be read (TimeoutError)" in explained
    )


@respx.mock
async def test_a_bad_port_in_an_ad_link_leaves_the_job_unverifiable(in_italy):
    shown, explained = await _checked(in_italy, f"{SITE}:8o80/lavora-con-noi/x")
    assert (
        shown.job["verification"].category == "unverifiable" and "couldn't be read (InvalidURL)" in explained
    )


@pytest.mark.parametrize(
    ("encoding", "body", "category", "said"),
    [
        ("gzip", gzip.compress(_page("open").encode()), "verified_page", "shows the job and a way to apply"),
        (
            "deflate",
            zlib.compress(_page("open").encode()),
            "verified_page",
            "shows the job and a way to apply",
        ),
        ("br", b"\x0b\x02\x80", "unverifiable", "not read: compressed in a format wwft can't read"),
        (
            "gzip",
            gzip.compress(b"<h1>Sviluppatore Backend</h1>" + b" " * PAGE_BYTES),
            "unverifiable",
            "over 2 MB",
        ),
    ],
)
@respx.mock
async def test_a_compressed_page_is_read_up_to_its_cap(in_italy, encoding, body, category, said):
    route = respx.get(JOB_PAGE).respond(200, content=body, headers={"Content-Encoding": encoding})
    shown, explained = await _checked(in_italy)
    assert route.calls.last.request.headers["Accept-Encoding"] == "gzip, deflate"
    assert shown.job["verification"].category == category and said in explained


@respx.mock
async def test_the_charset_comes_from_the_header_then_the_meta_tag(in_italy):
    page = '<meta charset="iso-8859-1"><h1>Addetto Contabilità</h1><a>Candidati</a>'.encode("latin-1")
    respx.get(JOB_PAGE).respond(200, content=page, headers={"Content-Type": "text/html"})
    (shown,) = await _verify(
        in_italy, _found(in_italy, f"Candidati su {JOB_PAGE}", title="Addetto Contabilità")
    )
    assert shown.job["verification"].category == "verified_page"


async def test_the_page_check_connects_to_the_address_it_checked(in_italy, offline_dns, monkeypatch):
    offline_dns["www.bottegarossi.it"] = "93.184.216.34"
    page = _page("open").encode()
    reply = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: %d\r\n\r\n%s" % (len(page), page)
    connected = []

    async def connect_tcp(backend, host, port, *args):
        connected.append((host, port))
        offline_dns["www.bottegarossi.it"] = "127.0.0.1"  # a rebind after the check changes nothing
        return httpcore.AsyncMockStream([reply])

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)
    shown, _ = await _checked(in_italy)
    assert connected == [("93.184.216.34", 443)]
    assert shown.job["verification"].category == "verified_page"


async def test_a_host_its_check_did_not_approve_is_never_connected():
    with pytest.raises(httpcore.ConnectError, match="www.bottegarossi.it was not checked"):
        await pages.PinnedBackend({}).connect_tcp("www.bottegarossi.it", 443)


def _spend(store, source, requests):
    for _ in range(requests):
        store.conn.execute(
            "INSERT INTO source_fetches (source, scope, kind, status, at) VALUES (?, ?, 'request', '200', ?)",
            (source, "verify", now()),
        )
    store.conn.commit()


@respx.mock
async def test_the_busy_step_names_the_host_out_of_checks(in_italy):
    careers = "https://careers.bottegarossi.it/x"
    _spend(in_italy, "page:careers.bottegarossi.it", 6)
    respx.get(JOB_PAGE).respond(302, headers={"Location": careers})
    _, explained = await _checked(in_italy)
    assert f"Page {careers} not checked: careers.bottegarossi.it was checked often just now." in explained


@pytest.mark.parametrize(
    ("path", "category"),
    [
        ("/login", "unverifiable"),
        ("/it/accedi/", "unverifiable"),
        ("/jobs/product-design-intern", "verified_page"),
    ],
)
@respx.mock
async def test_only_a_login_path_segment_makes_a_page_unreadable(in_italy, path, category):
    respx.get(JOB_PAGE).respond(302, headers={"Location": path})
    respx.get(f"{SITE}{path}").respond(200, html=_page("open"))
    shown, _ = await _checked(in_italy)
    assert shown.job["verification"].category == category


@pytest.mark.parametrize(
    ("location", "said"),
    [
        ("https://www.adzuna.it/land/ad/9", "an aggregator's page never counts"),
        ("https://www.adzuna.it./land/ad/9", "an aggregator's page never counts"),
        ("https://www.arbeitnow.com/jobs/1", "an aggregator's page never counts"),
        ("https://127.0.0.1:8080/admin/delete", "127.0.0.1 is not a public address"),
        ("https://intranet.bottegarossi.it/x", "intranet.bottegarossi.it is not a public address"),
        ("https://reserved.bottegarossi.it/x", "reserved.bottegarossi.it is not a public address"),
        ("https://cgnat.bottegarossi.it/x", "cgnat.bottegarossi.it is not a public address"),
        ("https://mapped.bottegarossi.it/x", "mapped.bottegarossi.it is not a public address"),
        ("http://www.bottegarossi.it/x", "not an https page"),
        ("file:///etc/passwd", "not an https page"),
    ],
)
@respx.mock  # only the employer's page has a route: any other request fails the test
async def test_every_redirect_hop_is_checked_before_it_is_fetched(in_italy, offline_dns, location, said):
    offline_dns.update(
        {
            "intranet.bottegarossi.it": "10.0.0.7",
            "reserved.bottegarossi.it": "::127.0.0.1",
            "cgnat.bottegarossi.it": "100.64.1.1",
            "mapped.bottegarossi.it": "::ffff:10.0.0.1",
        }
    )
    respx.get(JOB_PAGE).respond(302, headers={"Location": location})
    shown, explained = await _checked(in_italy)
    assert shown.job["verification"].category == "unverifiable" and said in explained


@respx.mock
async def test_redirects_are_followed_five_times_at_most(in_italy):
    hops = [respx.get(f"{SITE}/{hop}").respond(302, headers={"Location": f"/{hop + 1}"}) for hop in range(7)]
    _, explained = await _checked(in_italy, f"{SITE}/0")
    assert "not read: over 5 redirects" in explained
    assert [hop.called for hop in hops] == [True] * 6 + [False]


@respx.mock  # no route: any request would fail the test
async def test_an_ad_link_is_a_page_only_by_its_host(in_italy):
    _, explained = await _checked(
        in_italy, "https://169.254.169.254/latest/meta-data/?boards.greenhouse.io/x"
    )
    assert "No ATS board or employer page links to it." in explained


@respx.mock
async def test_a_page_over_the_cap_is_not_read(in_italy):
    respx.get(JOB_PAGE).respond(200, html=f"<h1>Sviluppatore Backend</h1>{'x' * PAGE_BYTES}")
    shown, explained = await _checked(in_italy)
    assert shown.job["verification"].category == "unverifiable" and "not read: over 2 MB" in explained


@respx.mock
async def test_an_ats_with_no_public_api_is_named_and_one_with_an_api_is_not(in_italy):
    inrecruiting, greenhouse = (
        "https://bottegarossi.intervieweb.it/annunci/1",
        "https://job-boards.greenhouse.io/bottegarossi/jobs/1",
    )
    for page in (inrecruiting, greenhouse):
        respx.get(page).respond(200, html=_page("javascript"))
    _, explained = await _checked(in_italy, inrecruiting)
    assert "ATS: inRecruiting, no public API." in explained
    other = _found(in_italy, f"Candidati su {greenhouse}", source_id="2", title="Magazziniere")
    (shown,) = await _verify(in_italy, other)
    assert "no public API" not in _explained(shown)


@respx.mock  # no route: any request would fail the test
async def test_no_adzuna_page_is_ever_fetched(in_italy):
    pointer = store_job(
        in_italy,
        "adzuna",
        source_id="9",
        url="https://www.adzuna.it/land/ad/9?se=x",
        title="Magazziniere",
        company="Adzuna",
        description="Lavora con noi: https://www.adzuna.it/land/ad/9",
    )
    (shown,) = await _verify(in_italy, pointer)
    assert shown.job["verification"].label() == "Unverifiable"
    assert "No ATS board or employer page links to it." in _explained(shown)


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
    today = datetime.now(UTC)
    assert found.method_text() == f"Greenhouse API, checked {today.day} {today:%b}"
    assert "in the open list of Greenhouse board bottegarossi" in _explained(shown)


def _off_the_boards_latest_fetch(store):
    set_setting(store, "sources.companies", ["greenhouse:bottegarossi"], "user")
    old = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    job_id = store_job(
        store,
        "greenhouse",
        scope="bottegarossi",
        seen_at=old,
        title="Backend",
        company="Bottega Rossi",
        url="https://job-boards.greenhouse.io/bottegarossi/jobs/7",
        source_id="7",
    )
    record_fetch(store.conn, "greenhouse", "bottegarossi", "ok", now())
    return job_id, respx.get("https://boards-api.greenhouse.io/v1/boards/bottegarossi/jobs/7").respond(404)


@respx.mock
async def test_a_job_its_board_no_longer_lists_is_closed(in_italy):
    job_id, _ = _off_the_boards_latest_fetch(in_italy)
    (closed,) = await _verify(in_italy, job_id)
    assert closed.set_aside[0].render() == "closed"
    assert "Greenhouse board bottegarossi no longer lists it." in _explained(closed)


@respx.mock
async def test_a_board_answering_with_no_json_falls_through_to_the_page(in_italy):
    set_setting(in_italy, "sources.companies", ["lever:bottegarossi"], "user")
    old = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    page = "https://jobs.lever.co/bottegarossi/abc"
    job_id = store_job(
        in_italy, "lever", scope="bottegarossi", seen_at=old, title="Sviluppatore Backend",
        company="Bottega Rossi", url=page, source_id="abc",
    )  # fmt: skip
    record_fetch(in_italy.conn, "lever", "bottegarossi", "ok", now())
    listed_id = store_job(
        in_italy, "greenhouse", scope="bottegarossi", title="Magazziniere", company="Bottega Rossi",
        url="https://job-boards.greenhouse.io/bottegarossi/jobs/7", source_id="7",
    )  # fmt: skip
    respx.get(url__regex=r"https://api(\.eu)?\.lever\.co/").respond(200, html="<html>maintenance</html>")
    respx.get(page).respond(200, html=_page("open"))
    shown = {c.job["id"]: c for c in await _verify(in_italy, job_id, listed_id)}
    assert shown[job_id].job["verification"].category == "verified_page"
    assert "Lever board bottegarossi couldn't say whether it is open." in _explained(shown[job_id])
    assert shown[listed_id].job["verification"].category == "verified_ats"


@respx.mock
async def test_the_ats_check_keeps_to_your_rate_limit_for_the_source(in_italy):
    job_id, route = _off_the_boards_latest_fetch(in_italy)
    set_setting(in_italy, "sources.rate_limits", {"greenhouse": 0.001}, "user")
    _spend(in_italy, "greenhouse", 1)
    respx.get("https://job-boards.greenhouse.io/bottegarossi/jobs/7").respond(403)  # the page check after
    (shown,) = await _verify(in_italy, job_id)
    assert not route.called
    assert "Greenhouse board bottegarossi couldn't say whether it is open." in _explained(shown)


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
async def test_by_date_the_best_scored_job_is_still_the_one_checked(in_italy):
    set_setting(in_italy, "verify.top_n", 1, "user")
    respx.get(JOB_PAGE).mock(return_value=httpx.Response(200, html=_page("open")))
    best = _found(in_italy, f"Candidati su {JOB_PAGE}", posted_at=date.today() - timedelta(days=9))
    newer = _found(in_italy, "Nessun link.", source_id="2", title="Magazziniere", posted_at=date.today())
    shown = await _verify(in_italy, best, newer, sort="date")  # given in score order
    assert {c.job["id"]: c.job["verification"] is not None for c in shown} == {best: True, newer: False}


@respx.mock
async def test_a_check_older_than_a_day_is_run_again_and_replaced(in_italy):
    route = respx.get(JOB_PAGE).respond(200, html=_page("open"))
    job_id = _found(in_italy, f"Candidati su {JOB_PAGE}")
    day_old = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    save(in_italy.conn, job_id, Verification("likely_open", Message.of("x.y", "old"), [], day_old))
    (shown,) = await _verify(in_italy, job_id)
    assert route.call_count == 1 and shown.job["verification"].category == "verified_page"
    assert stored(in_italy.conn, {job_id})[job_id].category == "verified_page"


@pytest.mark.parametrize("error", [httpx.ConnectError("down"), httpx.ReadTimeout("slow")])
@respx.mock
async def test_a_page_that_could_not_be_read_is_not_kept(in_italy, error):
    route = respx.get(JOB_PAGE).mock(side_effect=error)
    shown, explained = await _checked(in_italy)
    assert shown.job["verification"].category == "unverifiable" and "couldn't be read" in explained
    assert stored(in_italy.conn, {shown.job["id"]}) == {}
    route.mock(side_effect=None, return_value=httpx.Response(200, html=_page("open")))
    (again,) = await _verify(in_italy, shown.job["id"])
    assert again.job["verification"].category == "verified_page"


@respx.mock
async def test_page_checks_keep_to_the_hosts_rate_and_a_refused_one_is_not_kept(in_italy):
    respx.get(url__startswith=SITE).respond(200, html=_page("open"))
    ids = [
        _found(in_italy, f"Candidati su {SITE}/{n}", source_id=str(n), title=f"Sviluppatore Backend {n}")
        for n in range(7)
    ]
    shown = await _verify(in_italy, *ids)
    busy = [c for c in shown if "was checked often just now" in _explained(c)]
    assert len(busy) == 1 and len(stored(in_italy.conn, set(ids))) == 6


@respx.mock
async def test_unchecked_jobs_are_shown_under_any_minimum(in_italy):
    set_setting(in_italy, "verify.top_n", 1, "user")
    respx.get(JOB_PAGE).mock(return_value=httpx.Response(200, html=_page("javascript")))
    weak = _found(in_italy, f"Candidati su {JOB_PAGE}")
    unchecked = _found(in_italy, "Nessun link.", source_id="2", title="Magazziniere")
    assert [c.set_aside for c in await _verify(in_italy, weak, unchecked)] == [[], []]
    aside = await _verify(in_italy, weak, unchecked, min_verification="likely_open")
    assert [c.set_aside[0].render() if c.set_aside else None for c in aside] == [
        "below your minimum verification",
        None,
    ]
    set_setting(in_italy, "min_verification", "verified_page", "user")
    assert all(c.set_aside for c in await _verify(in_italy, weak))


@respx.mock
async def test_a_job_long_past_is_probably_closed(in_italy):
    old = _found(in_italy, "Nessun link.", posted_at=date.today() - timedelta(days=100))
    (shown,) = await _verify(in_italy, old)
    assert shown.set_aside[0].render() == "probably closed"
    assert "is long past" in _explained(shown) and "ask to see it anyway" in _explained(shown)


@respx.mock
async def test_the_explanation_starts_from_the_current_employer(in_italy):
    respx.get(JOB_PAGE).respond(200, html=_page("open"))
    shown, _ = await _checked(in_italy)
    set_company(in_italy, shown.job["id"], "Other Spa", "confirmed", "the user knows")
    (again,) = await _verify(in_italy, shown.job["id"])
    assert _explained(again).startswith("Employer set by you: Other Spa")


def _copy(store, n, client, place, remote):
    return _found(
        store,
        f"Jobgether recruits on behalf of {client}." if client else "Nessun link.",
        source_id=str(n),
        company="Jobgether",
        remote=remote,
        location=place,
        title="Data Engineer",
    )


@pytest.mark.parametrize(
    ("clients", "remote", "rows"),
    [
        (("Acme", "Acme"), "remote", 1),
        (("Acme", "Globex"), "remote", 2),
        ((None, None), "remote", 2),
        (("Acme", "Acme"), "onsite", 2),
    ],
)
async def test_recruiter_copies_of_one_clients_remote_job_are_one_job(in_italy, clients, remote, rows):
    places = ("Italy", "Spain")
    copies = [
        _copy(in_italy, n, client, place, remote)
        for n, (client, place) in enumerate(zip(clients, places, strict=True))
    ]
    set_setting(in_italy, "verify.top_n", 0, "user")
    shown = await _verify(in_italy, *copies)
    assert len(shown) == rows and sum(len(c.job["listings"]) for c in shown) == 2
