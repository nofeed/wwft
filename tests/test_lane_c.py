from datetime import UTC, datetime, timedelta

import pytest
import respx
from mcp import Client
from support.source_mocks import fixture, mock_sources

from wwft import applications, history, learning, lists
from wwft.applications import TrackApplication
from wwft.learning import Refusal
from wwft.lists import ListChange
from wwft.search import SearchFilters, search_jobs
from wwft.server import build_server
from wwft.settings import SettingError, current

ACME = ListChange(which="blacklist", action="add", kind="company", value="Epsilon S.r.l.", reason="spam")


async def _search(store):
    with respx.mock:
        mock_sources(respx.mock)
        return await search_jobs(store, SearchFilters(limit=100))


def _titles(result):
    return {job["title"] for job in result["jobs"]}


async def test_a_blacklisted_company_is_set_aside_with_its_explanation_and_the_opposite_edit_reverses(ready):
    assert "Software Engineer" in _titles(await _search(ready))
    lists.update_list(ready, ACME)
    result = await _search(ready)
    assert "Software Engineer" not in _titles(result)
    assert result["set_aside"] == {
        **{k: v for k, v in result["set_aside"].items() if not k.startswith("blacklisted")},
        "blacklisted: company Epsilon S.r.l. (spam)": 1,
    }
    assert lists.update_list(ready, ACME.model_copy(update={"action": "remove"}))["blacklist"] == []
    assert "Software Engineer" in _titles(await _search(ready))


async def test_a_whitelisted_match_is_flagged_and_never_hidden_by_the_blacklist(ready):
    lists.update_list(ready, ACME)
    lists.update_list(ready, ACME.model_copy(update={"which": "whitelist"}))
    result = await _search(ready)
    (job,) = [j for j in result["jobs"] if j["company"] == "Epsilon"]
    assert any(f.startswith("whitelisted: company") for f in job["flags"])


def test_list_edits_refuse_duplicates_and_unknown_entries(store):
    lists.update_list(store, ACME)
    with pytest.raises(SettingError, match="already on your blacklist"):
        lists.update_list(store, ACME)
    with pytest.raises(SettingError, match="not on your whitelist"):
        lists.update_list(store, ACME.model_copy(update={"which": "whitelist", "action": "remove"}))
    lists.update_list(store, ACME.model_copy(update={"action": "remove"}))
    assert lists.get_lists(store.conn)["blacklist"] == []


async def test_keyword_agency_and_platform_entries_match(ready):
    for kind, value in (
        ("keyword", "Platform Engineer"),
        ("platform", "remotive"),
        ("agency", "Berlin GmbH"),
    ):
        lists.update_list(ready, ListChange(which="blacklist", action="add", kind=kind, value=value))
    result = await _search(ready)
    assert not any(j["title"] == "Platform Engineer" for j in result["jobs"])
    assert not any(j["company"] == "Berlin GmbH" for j in result["jobs"])
    assert not any(s["name"] == "Remotive" for j in result["jobs"] for s in j["sources"])


async def test_a_repost_of_an_applied_job_is_set_aside_as_already_applied(ready):
    first = await _search(ready)
    prima = next(j for j in first["jobs"] if j["company"] == "Prima Assicurazioni")
    applications.track(ready, TrackApplication(job_id=prima["id"]))
    retitled = TrackApplication(
        company="Epsilon Srl", title="Software Engineer (m/f/d)", location="Milano (MI)", status="applied"
    )
    applications.track(ready, retitled)
    result = await _search(ready)
    assert not any(j["company"] in ("Prima Assicurazioni", "Epsilon") for j in result["jobs"])
    assert any(k.startswith("already applied") and "via Adzuna" in k for k in result["set_aside"])
    applications.track(
        ready,
        TrackApplication(
            company="Epsilon Srl", title="Software Engineer", location="Milano", status="rejected"
        ),
    )
    (epsilon,) = [j for j in (await _search(ready))["jobs"] if j["company"] == "Epsilon"]
    assert any(f.startswith("You were rejected for this role on ") for f in epsilon["flags"])


def test_tracking_keeps_a_status_history_and_filters(ready):
    row = applications.track(ready, TrackApplication(company="Acme", title="Dev", channel="referral"))
    applications.track(
        ready, TrackApplication(company="Acme", title="Dev", status="interviewing", note="call")
    )
    applications.track(ready, TrackApplication(company="Acme", title="Dev", status="interviewing"))
    (app,) = applications.list_applications(ready.conn, "interviewing", None, "acme")
    assert app["id"] == row["id"] and app["channel"] == "referral"
    assert [e["status"] for e in app["history"]] == ["applied", "interviewing"]
    assert applications.list_applications(ready.conn, "offer", None, None) == []
    with pytest.raises(SettingError, match="no job with id 99"):
        applications.track(ready, TrackApplication(job_id=99))
    with pytest.raises(SettingError, match="give a job_id"):
        applications.track(ready, TrackApplication(company="Acme"))


async def test_an_imported_history_sets_past_applications_aside(ready):
    table = (
        "| Company | Role | Date | Status | Città |\n|---|---|---|---|---|\n"
        "| Epsilon | Software Engineer | 2026-11-03 | applied | Milano |\n"
    )
    text = "- Backend Developer at Berlin GmbH\nnot a job line\nAcme - Dev 2026-13-45"
    assert history.import_history(ready, table) == {"imported": 1, "skipped": 0, "unreadable": []}
    assert history.import_history(ready, table)["skipped"] == 1
    done = history.import_history(ready, text)
    assert done["imported"] == 1 and len(done["unreadable"]) == 2
    csv_rows = "company,title,status\nOther,Thing,bogus\n"
    assert history.import_history(ready, csv_rows)["unreadable"] == ["Other,Thing,bogus"]
    result = await _search(ready)
    assert not any(j["company"] == "Epsilon" for j in result["jobs"])
    assert any("3 Nov via your history" in k for k in result["set_aside"])
    (berlin,) = [j for j in result["jobs"] if j["company"] == "Berlin GmbH"]
    assert any(f.startswith("You applied to the same role on ") for f in berlin["flags"])


async def test_a_refusal_proposes_confirmed_changes_that_appear_in_list_learned_and_undo_in_one_step(ready):
    result = await _search(ready)
    job = next(j for j in result["jobs"] if j["company"] == "Epsilon")
    refusal = Refusal(job_id=job["id"], reasons=["company", "sector", "wrong_stack"], text="gambling")
    done = learning.record_refusal(ready, refusal)
    assert [p["proposal"] for p in done["proposals"]] == [
        "add company Epsilon to your blacklist",
        "add keyword gambling to your blacklist",
    ]
    assert lists.get_lists(ready.conn)["blacklist"] == []  # nothing applied yet
    assert learning.record_refusal(ready, refusal)["proposals"] == []  # already proposed
    assert [r["status"] for r in learning.list_learned(ready.conn, None, None)] == ["proposed"] * 2
    report = learning.confirm_learning(ready, done["proposals"][0]["id"])
    assert report["status"] == "active" and report["undo"] == f"revert_learning {report['id']}"
    assert [(e["value"], e["source"]) for e in lists.get_lists(ready.conn)["blacklist"]] == [
        ("Epsilon", "learned")
    ]
    assert "Software Engineer" not in _titles(await _search(ready))
    with pytest.raises(SettingError, match="already applied"):
        learning.confirm_learning(ready, report["id"])
    (reverted,) = learning.revert_learning(ready, report["id"])
    assert reverted["status"] == "reverted" and "undo" not in reverted
    assert lists.get_lists(ready.conn)["blacklist"] == []
    with pytest.raises(SettingError, match="is not applied"):
        learning.revert_learning(ready, done["proposals"][1]["id"])
    assert learning.list_learned(ready.conn, "2999-01-01", None) == []
    assert len(learning.list_learned(ready.conn, None, "setting")) == 0


def refuse_for_pay(store, pays, currency="EUR", days_ago=0, lower=None):
    """One job per pay (its upper figure), each refused as too low; the proposals the last refusal made."""
    done = {}
    for pay in pays:
        store.conn.execute(
            "INSERT INTO jobs (dedupe_key, title, company, remote, description, first_seen_at, last_seen_at, "
            "salary_min, salary_max, currency, pay_period) "
            "VALUES (?, 'Dev', 'Acme', 'remote', 'd', 'x', 'x', ?, ?, ?, 'year')",
            (f"k{pay}{currency}{days_ago}{lower}", lower, pay, currency),
        )
        job_id = store.conn.execute("SELECT max(id) FROM jobs").fetchone()[0]
        done = learning.record_refusal(store, Refusal(job_id=job_id, reasons=["salary_too_low"]))
        stamp = (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()
        store.conn.execute("UPDATE feedback SET created_at = ? WHERE job_id = ?", (stamp, job_id))
        store.conn.commit()
    return done


def test_three_salary_refusals_propose_a_rounded_floor_naming_the_highest_pay_and_revert_all_resets(ready):
    assert refuse_for_pay(ready, [60000, 50000])["proposals"] == []
    done = refuse_for_pay(ready, [52000])
    (proposal,) = done["proposals"]
    assert proposal["proposal"].startswith("set salary_floor to") and "paid 60000" in proposal["proposal"]
    learning.confirm_learning(ready, proposal["id"])
    assert current(ready.conn, "salary_floor") == {"amount": 51000, "currency": "EUR"}
    assert all(r["status"] == "reverted" for r in learning.revert_learning(ready, "all"))
    assert current(ready.conn, "salary_floor") == {"amount": 45000, "currency": "EUR"}


@pytest.mark.parametrize(
    ("pays", "currency", "days_ago"),
    [
        ([60000, 50000, 44000], "EUR", 0),
        ([60000, 50000, 52000], "USD", 0),
        ([60000, 50000, 52000], "EUR", 91),
        ([60000, 50000, 52000], "EUR", 90.04),
    ],
)
def test_a_floor_is_not_proposed_below_the_floor_in_another_currency_or_after_90_days(
    ready, pays, currency, days_ago
):
    assert refuse_for_pay(ready, pays, currency, days_ago)["proposals"] == []


@pytest.mark.parametrize("period", ["month", "unknown"])
def test_a_floor_is_not_proposed_from_pay_that_is_not_yearly(ready, period):
    ready.conn.execute(
        f"CREATE TEMP TRIGGER not_yearly AFTER INSERT ON jobs "
        f"BEGIN UPDATE jobs SET pay_period = '{period}' WHERE id = new.id; END"
    )
    assert refuse_for_pay(ready, [60000, 50000, 52000])["proposals"] == []


async def test_lane_c_tools_over_mcp(ready):
    async with Client(build_server()) as client:
        change = {"which": "blacklist", "action": "add", "kind": "keyword", "value": "gambling"}
        assert not (await client.call_tool("update_list", {"change": change})).is_error
        assert (await client.call_tool("get_list", {})).structured_content["blacklist"][0][
            "value"
        ] == "gambling"
        tracked = await client.call_tool("track_application", {"application": {"company": "A", "title": "B"}})
        assert not tracked.is_error
        assert not (await client.call_tool("list_applications", {"status": "applied"})).is_error
        assert (await client.call_tool("import_history", {"content": "B at A"})).structured_content[
            "skipped"
        ] == 1
        assert (await client.call_tool("list_learned", {})).is_error is False
        assert (await client.call_tool("get_list", {"profile": "typo"})).is_error
        job_id = (await _search(ready))["jobs"][0]["id"]
        refusal = {"job_id": job_id, "reasons": ["sector"], "text": "gambling2"}
        fed = (await client.call_tool("give_feedback", {"refusal": refusal})).structured_content
        (proposal,) = fed["proposals"]
        confirmed = await client.call_tool("confirm_learning", {"learning_id": proposal["id"]})
        assert confirmed.structured_content["status"] == "active"
        assert (await client.call_tool("revert_learning", {"learning_id": 5})).is_error
        assert (await client.call_tool("update_list", {"change": change})).is_error  # duplicate


@respx.mock
async def test_an_application_matches_a_listing_written_with_another_gender_form(ready):
    routes = mock_sources(respx.mock)
    posting = fixture("lever_prima.json")[0]  # type: ignore[index]
    routes["lever_prima_eu"].respond(json=[posting | {"id": "a", "text": "Dottore/essa"}])
    applications.track(
        ready,
        TrackApplication(
            company="Prima Assicurazioni", title="Dottore (m/f)", location="Milano", status="applied"
        ),
    )
    result = await search_jobs(ready, SearchFilters(sources=["lever"]))
    assert not result["jobs"]
    assert any(reason.startswith("already applied") for reason in result["set_aside"])
