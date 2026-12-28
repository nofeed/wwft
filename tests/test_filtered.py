import pytest
import respx
from mcp import Client
from pydantic import ValidationError
from support.rules import judge
from support.source_mocks import mock_sources
from support.stored import store_job

from wwft import lists
from wwft.contracts import SET_ASIDE_CODES, ReasonCode, ResultRow
from wwft.extraction.models import Extraction
from wwft.filtered import _CHANGES, FilteredQuery, list_filtered, record_run
from wwft.layers import LayerError
from wwft.lists import ListChange
from wwft.packs import all_families, load_packs
from wwft.saved import delete_saved_search, run_saved_search, save_search
from wwft.search import SearchFilters, search_jobs
from wwft.server import build_server, get_job
from wwft.settings import SettingError

EPSILON = ListChange(which="blacklist", action="add", kind="company", value="Epsilon S.r.l.", reason="spam")


async def _search(store, **filters):
    with respx.mock:
        mock_sources(respx.mock)
        return await search_jobs(store, SearchFilters(limit=100, **filters))


def _listed(store, saved_search=None, limit=100, **query):
    return list_filtered(store.conn, FilteredQuery(saved_search=saved_search, limit=limit, **query))


def _epsilon(listed):
    (job,) = [job for job in listed["jobs"] if job["company"] == "Epsilon"]
    return job


async def test_every_job_the_search_counts_as_set_aside_is_listed_with_its_explanation(ready):
    lists.update_list(ready, EPSILON)
    result = await _search(ready)
    listed = _listed(ready)
    assert listed["total"] == sum(result["set_aside"].values()) > 0
    assert listed["search"] is None
    assert [job["score"] for job in listed["jobs"]] == sorted(
        (j["score"] for j in listed["jobs"]), reverse=True
    )
    assert _epsilon(listed)["set_aside"] == [
        {
            "code": "blacklisted",
            "explanation": "blacklisted: company Epsilon S.r.l. (spam)",
            "evidence": None,
            "what_would_change": "Remove the entry with update_list.",
        }
    ]
    assert all(aside["explanation"] for job in listed["jobs"] for aside in job["set_aside"])


async def test_get_job_shows_the_reasons_each_kept_run_set_it_aside_for(ready):
    lists.update_list(ready, EPSILON)
    save_search(ready, "daily", SearchFilters())
    with respx.mock:
        mock_sources(respx.mock)
        await run_saved_search(ready, "daily", only_new=False)
    await _search(ready)
    listed = _listed(ready)
    job = _epsilon(listed)
    runs = get_job(job["id"])["set_aside"]
    assert [run["search"] for run in runs] == [None, "daily"]
    assert runs[0]["ran_at"] == listed["ran_at"]
    assert runs[0]["set_aside"] == job["set_aside"]
    shown = "SELECT id FROM jobs WHERE id NOT IN (SELECT job_id FROM filter_results)"
    (shown_id, *_) = [row["id"] for row in ready.conn.execute(shown)]
    assert get_job(shown_id)["set_aside"] == []


async def test_a_job_set_aside_for_several_reasons_lists_them_all_the_deciding_one_first(ready):
    lists.update_list(ready, EPSILON)
    result = await _search(ready, locations=["Roma"])
    assert "blacklisted: company Epsilon S.r.l. (spam)" in result["set_aside"]
    job = _epsilon(_listed(ready))
    assert [aside["code"] for aside in job["set_aside"]] == ["blacklisted", "outside_locations"]
    assert [job["id"] for job in _listed(ready, reason=ReasonCode.BLACKLISTED)["jobs"]] == [job["id"]]
    behind = _listed(ready, reason=ReasonCode.OUTSIDE_LOCATIONS)  # not the deciding reason
    assert job["id"] in {found["id"] for found in behind["jobs"]}
    assert behind["total"] == len(behind["jobs"]) < _listed(ready)["total"]


def test_one_verdict_lists_its_reasons_in_check_order():
    families = all_families(load_packs(["it"]))
    filters = SearchFilters(role_families=["frontend"], locations=["Roma"])
    job = {"id": 1, "title": "Senior Backend Engineer", "remote": "onsite", "location": "Milano",
           "disagree": [], "listings": [], "salary_min": None, "salary_max": None, "description": "x",
           "extraction": Extraction()}  # fmt: skip
    reasons, _ = judge(filters, families=families).verdict(job)
    assert [reason.code for reason in reasons] == ["job.other_family", "job.outside_locations"]


async def test_a_quoted_reason_keeps_the_ads_words_apart_from_its_explanation(ready):
    await _search(ready)
    (job,) = _listed(ready, reason=ReasonCode.REMOTE_NAMED_COUNTRY)["jobs"]
    assert job["set_aside"][0] == {
        "code": "remote_named_country",
        "explanation": "hires in United States",
        "evidence": "USA Only",
        "what_would_change": _CHANGES[ReasonCode.REMOTE_NAMED_COUNTRY].render(),
    }


async def test_offset_and_limit_page_the_list(ready):
    await _search(ready, query="nothing matches this")
    total = _listed(ready)["total"]
    first = _listed(ready, limit=1)
    assert (len(first["jobs"]), first["total"], first["next_offset"]) == (1, total, 1)
    second = _listed(ready, limit=1, offset=1)
    assert second["jobs"] != first["jobs"]
    last = _listed(ready, limit=1, offset=total - 1)
    assert len(last["jobs"]) == 1 and last["next_offset"] is None


def test_a_flag_code_is_no_reason_to_list_by():
    with pytest.raises(ValidationError, match="whitelisted is a flag"):
        FilteredQuery(reason="whitelisted")


async def test_show_it_anyway_returns_the_full_row_for_that_answer_only(ready):
    lists.update_list(ready, EPSILON)
    await _search(ready)
    job_id = _epsilon(_listed(ready))["id"]
    shown = _listed(ready, show_anyway=[job_id])
    (row,) = shown["shown_anyway"]
    assert row["id"] == job_id and row["sources"] and row["set_aside"][0]["code"] == "blacklisted"
    assert job_id not in {job["id"] for job in shown["jobs"]}
    assert job_id in {job["id"] for job in _listed(ready)["jobs"]}  # nothing was saved
    with pytest.raises(SettingError, match="not set aside by that search: 999"):
        _listed(ready, show_anyway=[999])


async def test_the_latest_run_is_listed_or_the_latest_run_of_a_saved_search(ready):
    with pytest.raises(SettingError, match="run the search first"):
        _listed(ready)
    save_search(ready, "daily", SearchFilters(query="nothing matches this"))
    with respx.mock:
        mock_sources(respx.mock)
        await run_saved_search(ready, "daily", only_new=False)
    lists.update_list(ready, EPSILON)
    await _search(ready)
    assert _listed(ready)["total"] < _listed(ready, "daily")["total"]
    assert _listed(ready, "daily")["search"] == "daily"
    with pytest.raises(LayerError, match="search:nope"):
        _listed(ready, "nope")
    await _search(ready)
    with respx.mock:
        mock_sources(respx.mock)
        await run_saved_search(ready, "daily", only_new=False)
    assert _listed(ready)["search"] == "daily"  # the latest run, saved or not
    runs = ready.conn.execute("SELECT search FROM filter_runs ORDER BY id").fetchall()
    assert [run["search"] for run in runs] == [None, "daily"]  # only the latest run per key is kept
    kept = {row["run"] for row in ready.conn.execute("SELECT run FROM filter_results")}
    assert kept <= {run["id"] for run in ready.conn.execute("SELECT id FROM filter_runs")}
    delete_saved_search(ready, "daily")
    assert ready.conn.execute("SELECT count(*) FROM filter_runs WHERE search = 'daily'").fetchone()[0] == 0


def test_a_checked_job_shows_its_verification_and_every_set_aside_code_says_what_would_change_it(ready):
    job_id = store_job(ready, "arbeitnow", title="Dev", url="https://www.arbeitnow.com/jobs/1")
    fields = {"company": None, "location": None, "work_mode_evidence": None, "salary": None, "flags": []}
    row = ResultRow(
        id=job_id,
        title="Dev",
        remote="remote",
        date="today",
        sources=[],
        verification_method="ATS",
        verification_explanation="Gone from its board.",
        set_aside=[{"code": "closed", "explanation": "closed"}],
        **fields,
    )
    record_run(ready.conn, None, [row])
    (job,) = _listed(ready)["jobs"]
    assert job["verification_explanation"] == "Gone from its board."
    assert job["set_aside"][0]["what_would_change"] == "If you know it is still open, show it anyway."
    assert set(_CHANGES) == SET_ASIDE_CODES
    with pytest.raises(ValidationError, match="is a flag"):
        ResultRow.model_validate(
            row.model_dump() | {"set_aside": [{"code": "italian_likely_required", "explanation": "x"}]}
        )


async def test_the_list_filtered_tool(ready):
    lists.update_list(ready, EPSILON)
    await _search(ready)
    async with Client(build_server()) as client:
        found = await client.call_tool("list_filtered", {"query": {"reason": "blacklisted"}})
        assert [job["company"] for job in found.structured_content["jobs"]] == ["Epsilon"]
        assert (await client.call_tool("list_filtered", {"query": {"saved_search": "nope"}})).is_error
        assert (await client.call_tool("list_filtered", {"query": {"limit": 0}})).is_error
        assert (await client.call_tool("list_filtered", {"query": {"reason": "hybrid_option"}})).is_error
