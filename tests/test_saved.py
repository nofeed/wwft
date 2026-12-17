import json

import pytest
import respx
from mcp import Client
from support.source_mocks import fixture, mock_sources

from wwft.contracts import SearchFilters
from wwft.layers import LayerError
from wwft.saved import (
    create_profile,
    delete_saved_search,
    get_config,
    list_profiles,
    list_saved_searches,
    run_saved_search,
    save_search,
    set_active_profile,
)
from wwft.search import search_jobs
from wwft.server import build_server
from wwft.settings import SettingError, current, set_setting, undo_change


def _ids(result):
    return {job["id"] for job in result["jobs"]}


def _adzuna(mock, extra=0):
    body = fixture("adzuna_it.json")
    body["results"] = body["results"] + [
        {**body["results"][0], "id": f"new-{n}", "title": f"Backend Engineer {n}"} for n in range(extra)
    ]
    return mock.get("https://api.adzuna.com/v1/api/jobs/it/search/1").respond(json=body)


@respx.mock
async def test_only_new_returns_jobs_no_earlier_run_returned(ready):
    mock_sources(respx.mock)
    save_search(ready, "daily", SearchFilters(sources=["adzuna"], query="engineer"))
    first = await run_saved_search(ready, "daily", only_new=True)
    assert first["jobs"] and "already_seen" in first
    second = await run_saved_search(ready, "daily", only_new=True)
    assert second["jobs"] == [] and second["already_seen"] == first["total"]
    _adzuna(respx.mock, extra=1)
    third = await run_saved_search(ready, "daily", only_new=True)
    assert [job["title"] for job in third["jobs"]] == ["Backend Engineer 0"]
    everything = await run_saved_search(ready, "daily", only_new=False)
    assert everything["total"] == first["total"] + 1
    assert "already_seen" not in everything


@respx.mock
async def test_saved_filters_round_trip_and_later_parameters_default(ready):
    mock_sources(respx.mock)
    saved = save_search(ready, "w", SearchFilters(query="x", cursor="a:1", limit=5))
    assert "cursor" not in saved["filters"]
    ready.conn.execute("UPDATE saved_searches SET filters = ?", (json.dumps({"query": "old"}),))
    (found,) = list_saved_searches(ready.conn)["saved_searches"]
    assert found == {"name": "w", "filters": {"query": "old"}}
    assert (await run_saved_search(ready, "w", only_new=False))["jobs"] is not None
    assert delete_saved_search(ready, "w") == {"deleted": "w"}
    assert list_saved_searches(ready.conn) == {"saved_searches": []}
    with pytest.raises(LayerError, match="no such layer search:w"):
        await run_saved_search(ready, "w", only_new=False)


def test_names_are_checked(ready):
    with pytest.raises(LayerError, match="not a usable name"):
        create_profile(ready, "Bad Name")
    with pytest.raises(LayerError, match="profile:nope"):
        save_search(ready, "s", SearchFilters(profile="nope"))
    with pytest.raises(LayerError, match="profile:nope"):
        set_active_profile(ready, "nope")


def test_every_setting_resolves_through_global_profile_and_search(ready):
    create_profile(ready, "italy")
    save_search(ready, "daily", SearchFilters(profile="italy"))
    assert get_config(ready.conn, None, None)["remote"] == {"value": "any", "layer": "global"}
    assert get_config(ready.conn, None, None)["sources.max_wait_seconds"] == {
        "value": 2.0,
        "layer": "default",
    }
    assert get_config(ready.conn, None, None)["spoken_languages"] == {"value": None, "layer": "unknown"}
    set_setting(ready, "protected_category", "no", "user")
    assert get_config(ready.conn, None, None)["protected_category"] == {"value": "set", "layer": "global"}
    profile = set_setting(ready, "profile:italy/remote", "onsite", "user")
    assert profile.field == "profile:italy/remote"
    assert current(ready.conn, "remote") == "any"  # a profile applies only while it is in use
    assert get_config(ready.conn, "italy", None)["remote"] == {"value": "onsite", "layer": "profile:italy"}
    search = set_setting(ready, "search:daily/remote", "hybrid", "user")
    config = get_config(ready.conn, None, "daily")
    assert config["remote"] == {"value": "hybrid", "layer": "search:daily"}
    set_active_profile(ready, "italy")
    assert get_config(ready.conn, None, None)["remote"]["layer"] == "profile:italy"
    undo_change(ready, search.change_id)
    assert get_config(ready.conn, None, "daily")["remote"]["layer"] == "profile:italy"
    undo_change(ready, profile.change_id)
    assert get_config(ready.conn, None, "daily")["remote"] == {"value": "any", "layer": "global"}
    with pytest.raises(SettingError, match="already undone"):
        undo_change(ready, profile.change_id)


def test_a_layer_override_is_unset_with_null_and_undone_in_order(ready):
    create_profile(ready, "eu")
    first = set_setting(ready, "profile:eu/locations", ["Berlin"], "user")
    second = set_setting(ready, "profile:eu/locations", None, "user")
    assert get_config(ready.conn, "eu", None)["locations"] == {"value": ["Milano"], "layer": "global"}
    with pytest.raises(SettingError, match=f"undo change {second.change_id} first"):
        undo_change(ready, first.change_id)
    undo_change(ready, second.change_id)
    assert get_config(ready.conn, "eu", None)["locations"]["layer"] == "profile:eu"


def test_layers_refuse_unknown_owners_and_api_keys(ready):
    with pytest.raises(LayerError, match="no such layer profile:nope"):
        set_setting(ready, "profile:nope/remote", "any", "user")
    with pytest.raises(LayerError, match="no such layer team:x"):
        set_setting(ready, "team:x/remote", "any", "user")
    create_profile(ready, "eu")
    with pytest.raises(LayerError, match="API keys are global"):
        set_setting(ready, "profile:eu/sources.adzuna.app_key", "k", "user")


def test_deleting_a_search_removes_its_overrides(ready):
    save_search(ready, "daily", SearchFilters())
    set_setting(ready, "search:daily/remote", "hybrid", "user")
    delete_saved_search(ready, "daily")
    assert (
        ready.conn.execute("SELECT count(*) FROM preferences WHERE field LIKE 'search:%'").fetchone()[0] == 0
    )
    assert list_profiles(ready.conn) == {"profiles": [], "active": None}


@respx.mock
async def test_two_profiles_run_different_searches(ready):
    mock_sources(respx.mock)
    for name, remote in (("office", "onsite"), ("anywhere", "remote")):
        create_profile(ready, name)
        set_setting(ready, f"profile:{name}/remote", remote, "user")
        save_search(ready, name, SearchFilters(profile=name, sources=["adzuna"]))
    office = await run_saved_search(ready, "office", only_new=False)
    anywhere = await run_saved_search(ready, "anywhere", only_new=False)
    assert office["applied_preferences"]["remote"] == "onsite"
    assert anywhere["applied_preferences"]["remote"] == "remote"
    # The one job with a work mode is hybrid by its wording, not measured yet (R2): for the remote profile it
    # is flagged "not remote", not set aside.
    assert [job["flags"] for job in office["jobs"]] != [job["flags"] for job in anywhere["jobs"]]
    set_active_profile(ready, "office")
    plain = await search_jobs(ready, SearchFilters(sources=["adzuna"]))
    assert plain["applied_preferences"]["remote"] == "onsite"
    named = await search_jobs(ready, SearchFilters(sources=["adzuna"], profile="anywhere"))
    assert named["applied_preferences"]["remote"] == "remote"
    assert current(ready.conn, "remote") == "any"  # nothing leaks out of the search


async def test_the_tools_work_end_to_end_and_are_gated(ready):
    async with Client(build_server()) as client:
        calls = [
            ("create_profile", {"name": "eu"}),
            ("update_preferences", {"field": "remote", "value": "remote", "layer": "profile:eu"}),
            ("save_search", {"name": "s", "filters": {"profile": "eu"}}),
            ("update_preferences", {"field": "remote", "value": "hybrid", "layer": "search:s"}),
        ]
        for name, args in calls:
            assert not (await client.call_tool(name, args)).is_error
        config = (await client.call_tool("get_config", {"search": "s"})).structured_content
        assert config["remote"] == {"value": "hybrid", "layer": "search:s"}
        listed = (await client.call_tool("list_profiles", {})).structured_content
        assert listed == {"profiles": ["eu"], "active": None}
        bad = await client.call_tool("get_config", {"profile": "nope"})
        assert bad.is_error and "no such layer" in bad.content[0].text


def test_deleting_a_search_keeps_names_with_wildcards_apart_and_blocks_its_undo(ready):
    for name in ("a_b", "axb"):
        save_search(ready, name, SearchFilters())
    gone = set_setting(ready, "search:a_b/remote", "hybrid", "user")
    kept = set_setting(ready, "search:axb/remote", "onsite", "user")
    delete_saved_search(ready, "a_b")
    assert get_config(ready.conn, None, "axb")["remote"] == {"value": "onsite", "layer": "search:axb"}
    with pytest.raises(SettingError, match="already undone"):
        undo_change(ready, gone.change_id)
    undo_change(ready, kept.change_id)


@pytest.mark.parametrize(
    ("field", "layer"),
    [
        ("remote", ""),
        ("profile:eu/remote", "global"),
        ("profile:eu/remote", "profile:eu"),
        ("a/remote", "profile:eu"),
    ],
)
async def test_a_layer_is_required_and_agrees_with_the_field(ready, field, layer):
    create_profile(ready, "eu")
    async with Client(build_server()) as client:
        result = await client.call_tool(
            "update_preferences", {"field": field, "value": "any", "layer": layer}
        )
    assert result.is_error and "without a /" in result.content[0].text
    assert ready.conn.execute("SELECT count(*) FROM preferences WHERE field LIKE '%/%'").fetchone()[0] == 0
    with pytest.raises(LayerError, match="without a /"):
        set_setting(ready, "/remote", "any", "user")


@respx.mock
async def test_only_new_records_just_the_page_served(ready):
    mock_sources(respx.mock)
    save_search(ready, "daily", SearchFilters(sources=["adzuna"], limit=1))
    shown = []
    for _ in range(4):
        page = await run_saved_search(ready, "daily", only_new=True)
        assert len(page["jobs"]) == 1 and page["total"] == 4 - len(shown)
        shown.append(page["jobs"][0]["id"])
    assert len(set(shown)) == 4
    assert (await run_saved_search(ready, "daily", only_new=True))["jobs"] == []


def test_saving_a_name_again_replaces_the_filters_and_keeps_the_runs(ready):
    save_search(ready, "daily", SearchFilters(query="a"))
    ready.conn.execute("INSERT INTO search_runs (search, ran_at, job_ids) VALUES ('daily', 'now', '[1]')")
    assert save_search(ready, "daily", SearchFilters(query="b"))["filters"]["query"] == "b"
    assert list_saved_searches(ready.conn)["saved_searches"][0]["filters"]["query"] == "b"
    assert ready.conn.execute("SELECT count(*) FROM search_runs").fetchone()[0] == 1


def test_a_layer_write_retags_against_global_markets(ready):
    create_profile(ready, "eu")
    change = set_setting(ready, "profile:eu/markets", ["it"], "user")
    assert change.field == "profile:eu/markets" and change.effect == {}
