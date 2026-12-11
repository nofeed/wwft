import time
from importlib import import_module

import pytest
from pydantic import ValidationError

from wwft import applications, history, learning, lists
from wwft.applications import TrackApplication
from wwft.learning import Refusal
from wwft.lists import ListChange
from wwft.pipeline import Candidate, PipelineContext
from wwft.search import SearchFilters
from wwft.settings import SettingError, current, set_setting, undo_change, unreported_changes


def _job(job_id=1, urls=(), **fields):
    job = {
        "id": job_id,
        "title": f"Role {job_id}",
        "company": "Acme",
        "location": "Milano",
        "description": "text",
    }
    return job | fields | {"listings": [{"source": "x", "url": url} for url in urls]}


async def _stage(store, jobs, names=None):
    ctx = PipelineContext(store, SearchFilters(), set(), None, [], names or {})  # type: ignore[arg-type]
    return await lists.apply_lists([Candidate(job) for job in jobs], ctx)


def _add(store, kind, value, which="blacklist"):
    lists.update_list(store, ListChange(which=which, action="add", kind=kind, value=value), "user")


@pytest.mark.parametrize("value", ["!!!", "---", "()"])
def test_a_list_value_without_letters_or_digits_is_refused(store, value):
    with pytest.raises(ValidationError):
        ListChange(which="blacklist", action="add", kind="company", value=value)
    with pytest.raises(SettingError):
        set_setting(store, "lists.blacklist", [{"kind": "company", "value": value, "added_at": "x"}], "user")


async def test_keywords_match_whole_words_and_agencies_only_the_company(store):
    _add(store, "keyword", "java")
    _add(store, "agency", "hays")
    jobs = [
        _job(1, description="we use javascript"),
        _job(2, description="we use Java daily"),
        _job(3, description="placed by hays", company="Acme"),
        _job(4, company="Hays Italia"),
        _job(5, company=None, title="Dev"),
    ]
    result = await _stage(store, jobs)
    assert [bool(c.set_aside) for c in result] == [False, True, False, True, False]


async def test_platform_entries_match_the_host_label_or_suffix_not_a_substring(store):
    _add(store, "platform", "work")
    _add(store, "platform", "lever")
    jobs = [
        _job(1, urls=["https://www.workable.com/j/1"]),
        _job(2, urls=["https://jobs.lever.co/acme/1"]),
        _job(3, urls=["https://clever.com/1"]),
        _job(4, urls=["https://work.example/1"]),
    ]
    assert [bool(c.set_aside) for c in await _stage(store, jobs)] == [False, True, False, True]


async def test_a_platform_entry_with_a_domain_matches_its_subdomains(store):
    _add(store, "platform", "lever.co")
    jobs = [_job(1, urls=["https://jobs.lever.co/a"]), _job(2, urls=["https://notlever.co/a"])]
    assert [bool(c.set_aside) for c in await _stage(store, jobs)] == [True, False]


async def test_the_lists_stage_keeps_another_stages_set_aside(store):
    _add(store, "company", "Acme")
    ctx = PipelineContext(store, SearchFilters(), set(), None, [], {})  # type: ignore[arg-type]
    earlier = Candidate(_job(), set_aside=lists.Message.of("job.too_old", "old"))
    (kept,) = await lists.apply_lists([earlier], ctx)
    assert kept.set_aside.code == "job.too_old"


async def test_simple_duplicates_need_the_same_company_and_city(store):
    jobs = [
        _job(1, title="Rails Developer"),
        _job(2, title="Rails Developer (m/f/d)"),
        _job(3, title="Rails Developer", location="Roma"),
        _job(4, title="Rails Developer", company="Other"),
        _job(5, title="Chef"),
    ]
    result = await _stage(store, jobs)
    assert [c.set_aside.code if c.set_aside else None for c in result] == [
        None,
        "job.duplicate",
        None,
        None,
        None,
    ]


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        ("Rails Developer", "Senior Rails Developer", True),
        ("Junior Dev", "Lead Dev", True),
        ("Python Developer", "Java Developer", False),
        ("Python Developer", "Senior Python Developer (m/f/d)", True),
        ("Python Developer", "Developer", False),
        ("Rails Developer", "Rails Developer Remote Europe", False),
        ("Rails Developer", "Rails", False),
    ],
)
def test_similar_titles_ignore_seniority_and_not_stack(first, second, same):
    assert applications.similar_titles(first, second) is same


def test_find_application_by_job_id_and_list_filters(ready):
    ready.conn.execute(
        "INSERT INTO jobs (dedupe_key, title, company, remote, description, first_seen_at, last_seen_at) "
        "VALUES ('k', 'Dev', 'Acme', 'remote', 'd', 'x', 'x')"
    )
    ready.conn.execute(
        "INSERT INTO job_sources (job_id, source, source_id, scope, url, raw, first_seen_at, last_seen_at) "
        "VALUES (1, 'adzuna', '1', 'it', 'https://x.example', '{}', 'x', 'x')"
    )
    ready.conn.commit()
    row = applications.track(ready, TrackApplication(job_id=1, applied_at="2026-11-01"))
    assert applications.find_application(ready.conn, 1, None, "ignored") == row["id"]
    assert applications.find_application(ready.conn, 2, "Acme", "Dev") is None
    applications.track(ready, TrackApplication(company="Beta", title="Ops", applied_at="2026-12-01"))
    ids = lambda **kw: [a["company"] for a in applications.list_applications(ready.conn, **kw)]  # noqa: E731
    assert ids(status=None, since=None, company=None) == ["Beta", "Acme"]
    assert ids(status=None, since=__import__("datetime").date(2026, 11, 15), company=None) == ["Beta"]
    assert ids(status=None, since=None, company="acm") == ["Acme"]


def test_bullets_in_pasted_text(ready):
    text = "* Dev at Acme\n+ Acme - Ops\n1. Dev at Beta\n2) Gamma: Ops\n- Dev at Delta"
    entries, unreadable = history.parse_history(text)
    assert unreadable == [] and [e["company"] for e in entries] == ["Acme", "Acme", "Beta", "Gamma", "Delta"]


def test_import_reads_bom_quoted_multiline_cells_semicolons_and_titles_above_the_table():
    csv_text = '﻿Company,Role\n"Acme, Inc","Dev\nteam lead"\n'
    (entry,), bad = history.parse_history(csv_text)
    assert (entry["company"], entry["title"], bad) == ("Acme, Inc", "Dev\nteam lead", [])
    (entry,), _ = history.parse_history("company;title;date\nAcme;Dev;2026-11-03\n")
    assert entry["applied_at"] == "2026-11-03"
    (entry,), _ = history.parse_history(
        "# My applications\n\n| Company | Title |\n|---|---|\n| Acme | Dev |\n"
    )
    assert entry["company"] == "Acme"


@pytest.mark.parametrize("line", ["Acme - Dev at Beta", "Acme - Dev |", "Dev at Acme |", "Dev at Acme,"])
def test_ambiguous_or_untidy_text_lines_are_unreadable(line):
    assert history.parse_history(line) == ([], [line])


def test_a_title_keeps_its_closing_parenthesis():
    (entry,), _ = history.parse_history("Acme - Developer (m/f/d)")
    assert entry["title"] == "Developer (m/f/d)"


def test_an_unknown_channel_is_unreadable_on_import():
    csv_text = "company,title,channel\nAcme,Dev,carrier pigeon\nBeta,Ops,referral\n"
    entries, bad = history.parse_history(csv_text)
    assert [e["company"] for e in entries] == ["Beta"] and bad == ["Acme,Dev,carrier pigeon"]


def test_reimporting_thousands_of_rows_is_linear(ready):
    rows = "company,title\n" + "".join(f"Company {n},Role {n}\n" for n in range(3000))
    start = time.perf_counter()
    assert history.import_history(ready, rows)["imported"] == 3000
    assert history.import_history(ready, rows) == {"imported": 0, "skipped": 3000, "unreadable": []}
    assert time.perf_counter() - start < 10


def test_the_first_event_uses_the_applied_date_and_a_bare_note_is_recorded(ready):
    row = applications.track(ready, TrackApplication(company="A", title="B", applied_at="2026-11-03"))
    assert row["history"][0]["date"] == "2026-11-03"
    row = applications.track(ready, TrackApplication(company="A", title="B", note="sent a reminder"))
    assert [(e["status"], e["note"]) for e in row["history"]] == [
        ("applied", None),
        ("applied", "sent a reminder"),
    ]


async def test_the_lists_stage_is_fast_on_many_jobs_and_long_descriptions(ready):
    _add(ready, "keyword", "gambling")
    _add(ready, "agency", "hays")
    _add(ready, "platform", "toptal")
    _add(ready, "company", "Evil")
    history.import_history(ready, "company,title\n" + "".join(f"C{n},Role {n}\n" for n in range(500)))
    jobs = [
        _job(n, title=f"Role {n}", company=f"Firm {n % 50}", description="word " * 400) for n in range(2000)
    ]
    long = _job(9999, description="lorem ipsum " * 17000)
    start = time.perf_counter()
    await _stage(ready, [*jobs, long])
    assert time.perf_counter() - start < 2


def _stored_job(store):
    store.conn.execute(
        "INSERT INTO jobs (dedupe_key, title, company, remote, description, first_seen_at, last_seen_at, "
        "salary_max, currency) VALUES ('k', 'Dev', 'Acme', 'remote', 'd', 'x', 'x', 50000, 'EUR')"
    )
    store.conn.commit()


def test_confirming_a_floor_proposal_refuses_when_the_floor_changed_since(ready):
    _stored_job(ready)
    done = learning.record_refusal(ready, Refusal(job_id=1, reasons=["salary_too_low"]))
    set_setting(ready, "salary_floor", {"amount": 47000, "currency": "EUR"}, "user")
    with pytest.raises(SettingError, match="changed since"):
        learning.confirm_learning(ready, done["proposals"][0]["id"])
    assert current(ready.conn, "salary_floor")["amount"] == 47000


def test_revert_all_goes_by_change_id_newest_first(ready):
    _stored_job(ready)
    first = learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))
    second = learning.record_refusal(ready, Refusal(job_id=1, reasons=["sector"], text="gambling"))
    learning.confirm_learning(ready, second["proposals"][0]["id"])  # rule 2 first, then rule 1
    learning.confirm_learning(ready, first["proposals"][0]["id"])
    done = learning.revert_learning(ready, "all")
    assert [r["status"] for r in done] == ["reverted", "reverted"]
    assert [r["id"] for r in done] == [first["proposals"][0]["id"], second["proposals"][0]["id"]]
    assert lists.get_lists(ready.conn)["blacklist"] == []


async def test_a_title_only_match_is_a_possible_duplicate_flag_not_a_set_aside(ready):
    applications.track(ready, TrackApplication(title="Rails Developer", applied_at="2026-11-03"))
    result = await _stage(ready, [_job(1, title="Senior Rails Developer"), _job(2, title="Chef")])
    assert result[0].set_aside is None
    assert [flag.render() for flag in result[0].flags] == [
        'Possible duplicate: on 3 Nov you applied to "Rails Developer" (no company recorded)'
    ]
    assert result[1].flags == []
    applications.track(ready, TrackApplication(company="Beta", title="Ops Engineer", applied_at="2026-11-04"))
    (nameless,) = await _stage(ready, [_job(3, title="Ops Engineer", company=None)])
    assert nameless.set_aside is None and "4 Nov" in nameless.flags[0].render()
    (same,) = await _stage(ready, [_job(4, title="Ops Engineer", company="Beta Srl")])
    assert same.set_aside.render() == "already applied on 4 Nov via your history"


def test_undo_change_reverses_a_status_change_with_an_event_and_deletes_nothing(ready):
    applications.track(ready, TrackApplication(company="A", title="B"))
    moved = applications.track(ready, TrackApplication(company="A", title="B", status="interviewing"))
    done = undo_change(ready, moved["change_id"])
    assert done.value == "applied"
    (app,) = applications.list_applications(ready.conn, None, None, None)
    assert app["current_status"] == "applied"
    assert [(e["status"], e["source"]) for e in app["history"]] == [
        ("applied", "user"), ("interviewing", "user"), ("applied", "undo"),
    ]  # fmt: skip
    with pytest.raises(SettingError, match="already undone"):
        undo_change(ready, moved["change_id"])
    first = applications.track(ready, TrackApplication(company="A", title="B", status="offer"))
    applications.track(ready, TrackApplication(company="A", title="B", status="rejected"))
    with pytest.raises(SettingError, match="has changed since"):
        undo_change(ready, first["change_id"])


def test_old_deal_breakers_move_into_the_blacklist_once_with_a_learning_log_item_and_undo(ready):
    ready.conn.execute(
        "INSERT INTO preferences (field, value, source, updated_at) VALUES "
        "('deal_breakers', '[\"gambling\"]', 'user', 'x'), ('platform_denylist', '[\"toptal\"]', 'user', 'x')"
    )
    migrate = import_module("wwft.migrations.0201_deal_breakers_to_blacklist").migrate
    migrate(ready.conn)
    migrate(ready.conn)  # nothing left to move
    assert [(e["kind"], e["value"]) for e in lists.get_lists(ready.conn)["blacklist"]] == [
        ("keyword", "gambling"), ("platform", "toptal"),
    ]  # fmt: skip
    assert (
        ready.conn.execute(
            "SELECT count(*) FROM preferences WHERE field LIKE '%denylist' OR field = 'deal_breakers'"
        ).fetchone()[0]
        == 0
    )
    (item,) = learning.list_learned(ready.conn, None, "migration")
    assert item["status"] == "active" and item["what"].endswith("2 blacklist entries")
    assert unreported_changes(ready.conn)[0]["source"] == "migration"
    learning.revert_learning(ready, item["id"])
    assert lists.get_lists(ready.conn)["blacklist"] == []
