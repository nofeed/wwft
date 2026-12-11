import time
from importlib import import_module

import pytest
from pydantic import ValidationError
from test_lane_c import _search, refuse_for_pay

from wwft import applications, history, learning, lists, saved
from wwft.applications import TrackApplication
from wwft.learning import Refusal
from wwft.lists import ListChange
from wwft.pipeline import Candidate, PipelineContext, set_aside_counts
from wwft.search import SearchFilters, _summary
from wwft.settings import SettingError, current, parse_text, set_setting, undo_change, unreported_changes


def _job(job_id=1, urls=(), **fields):
    job = {
        "id": job_id,
        "title": f"Role {job_id}",
        "company": "Acme",
        "location": "Milano",
        "description": "text",
    }
    return job | fields | {"listings": [{"source": "x", "url": url} for url in urls]}


async def _stage(store, jobs, sources=None):
    ctx = PipelineContext(store, SearchFilters(), set(), None, [], sources or {})  # type: ignore[arg-type]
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
        ("Python Backend Software Developer", "Java Backend Software Developer", False),
        ("Python Developer", "Senior Python Developer (m/f/d)", True),
        ("Python Developer", "Developer", False),
        ("Rails Developer", "Rails Developer Remote Europe", False),
        ("Rails Developer", "Rails", False),
    ],
)
def test_similar_titles_ignore_seniority_and_not_stack(first, second, same):
    assert applications.History([], frozenset()).similar_titles(first, second) is same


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
    assert applications.find_application(ready.conn, 1, None, "ignored", frozenset()) == row["id"]
    assert applications.find_application(ready.conn, 2, "Acme", "Dev", frozenset()) == row["id"]  # by name
    assert applications.find_application(ready.conn, 2, "Acme", "Ops", frozenset()) is None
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
    start = time.process_time()
    assert history.import_history(ready, rows)["imported"] == 3000
    assert history.import_history(ready, rows) == {"imported": 0, "skipped": 3000, "unreadable": []}
    assert time.process_time() - start < 10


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
    start = time.process_time()
    await _stage(ready, [*jobs, long])
    assert time.process_time() - start < 6


def _stored_job(store):
    store.conn.execute(
        "INSERT INTO jobs (dedupe_key, title, company, remote, description, first_seen_at, last_seen_at, "
        "salary_max, currency) VALUES ('k', 'Dev', 'Acme', 'remote', 'd', 'x', 'x', 50000, 'EUR')"
    )
    store.conn.commit()


def test_confirming_a_floor_proposal_refuses_when_the_floor_changed_since(ready):
    done = refuse_for_pay(ready, [60000, 50000, 52000])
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
    assert same.set_aside.render() == 'already applied: "4 Nov via your history"'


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


def _first_job(store, company="Acme"):
    store.conn.execute(
        "INSERT INTO jobs (dedupe_key, title, company, remote, description, first_seen_at, last_seen_at) "
        "VALUES ('k', 'Dev', ?, 'remote', 'd', 'x', 'x')",
        (company,),
    )
    store.conn.commit()


def _old_prefs(store, **rows):
    marks = ", ".join(f"('{field}', '{value}', 'user', 'x')" for field, value in rows.items())
    store.conn.execute(f"INSERT INTO preferences (field, value, source, updated_at) VALUES {marks}")


def _migrate(store):
    import_module("wwft.migrations.0201_deal_breakers_to_blacklist").migrate(store.conn)


def test_the_migration_skips_values_that_make_no_entry_and_names_them(ready):
    _old_prefs(ready, deal_breakers='["gambling", "!!!"]')
    _migrate(ready)
    lists.update_list(
        ready, ListChange(which="blacklist", action="add", kind="company", value="Acme"), "user"
    )
    assert [e["value"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["gambling", "Acme"]
    (item,) = learning.list_learned(ready.conn, None, "migration")
    assert item["evidence"]["skipped"] == ["!!!"]


def test_the_migration_moves_each_layers_old_keys_into_that_layers_blacklist(ready):
    saved.create_profile(ready, "it")
    _old_prefs(ready, **{"deal_breakers": '["gambling"]', "profile:it/deal_breakers": '["casino"]'})
    _migrate(ready)
    left = ready.conn.execute("SELECT field FROM preferences WHERE field LIKE '%deal_breakers'").fetchall()
    assert left == []
    layered = ready.conn.execute("SELECT value FROM preferences WHERE field = 'profile:it/lists.blacklist'")
    assert [e["value"] for e in __import__("json").loads(layered.fetchone()["value"])] == ["casino"]
    assert [e["value"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["gambling"]
    assert len(learning.list_learned(ready.conn, None, "migration")) == 2


async def test_a_company_entry_hides_only_the_whole_name_and_flags_a_longer_one(ready):
    _add(ready, "company", "Prima S.p.A.")
    jobs = [_job(1, company="Prima Srl"), _job(2, company="Prima Industrie SpA")]
    exact, longer = await _stage(ready, jobs)
    assert exact.set_aside is not None and longer.set_aside is None
    assert [f.render() for f in longer.flags] == ["possibly a blacklisted company: Prima S.p.A."]


async def test_an_entry_made_only_of_a_legal_form_matches_no_company(store):
    _add(store, "company", "S.p.A.")
    (job,) = await _stage(store, [_job(1, company="Acme S.p.A.")])
    assert job.set_aside is None and job.flags == []


async def test_a_keyword_is_a_whole_word(store):
    _add(store, "keyword", "script")
    result = await _stage(store, [_job(1, description="javascript"), _job(2, description="a script here")])
    assert [bool(c.set_aside) for c in result] == [False, True]


async def test_the_search_summary_has_one_line_per_reason(ready):
    jobs = [
        _job(n, title=f"{t} Engineer{x}")
        for n, (t, x) in enumerate([("Rails", ""), ("Rails", " (m/f/d)"), ("Ops", ""), ("Ops", " (m/f/d)")])
    ]
    summary = _summary(set_aside_counts(await _stage(ready, jobs)))
    assert list(summary.values()) == [2] and next(iter(summary)).startswith("duplicate (")


def test_tracking_by_job_after_tracking_by_name_is_one_application(ready):
    _first_job(ready)
    ready.conn.execute(
        "INSERT INTO job_sources (job_id, source, source_id, scope, url, raw, first_seen_at, last_seen_at) "
        "VALUES (1, 'adzuna', '1', 'it', 'https://x.example', '{}', 'x', 'x')"
    )
    applications.track(ready, TrackApplication(company="Acme", title="Dev", status="interviewing"))
    applications.track(ready, TrackApplication(job_id=1))
    (app,) = applications.list_applications(ready.conn, None, None, None)
    assert (app["job_id"], app["current_status"]) == (1, "interviewing")


def test_undo_of_a_status_change_refuses_while_a_later_change_stands_and_names_it(ready):
    applications.track(ready, TrackApplication(company="A", title="B"))
    first = applications.track(ready, TrackApplication(company="A", title="B", status="interviewing"))
    second = applications.track(ready, TrackApplication(company="A", title="B", status="rejected"))
    third = applications.track(ready, TrackApplication(company="A", title="B", status="interviewing"))
    with pytest.raises(SettingError) as refused:
        undo_change(ready, first["change_id"])
    assert f"undo change {third['change_id']}, {second['change_id']} first" in str(refused.value)
    undo_change(ready, third["change_id"])
    undo_change(ready, second["change_id"])
    assert undo_change(ready, first["change_id"]).value == "applied"


def test_one_employer_has_one_key_across_legal_forms(ready):
    history.import_history(ready, "Dev at Acme Srl")
    assert history.import_history(ready, "Dev at Acme")["skipped"] == 1
    assert history.import_history(ready, "Dev at Acme Srl\nDev at Acme Srl") == {
        "imported": 0, "skipped": 2, "unreadable": [],
    }  # fmt: skip
    assert history.import_history(ready, "Ops at Beta\nOps at Beta")["imported"] == 1


def test_common_header_names_are_read():
    entries, bad = history.parse_history("Company Name,Job Title,Date Applied\nAcme,Dev,2026-11-03\n")
    assert (entries[0]["company"], entries[0]["title"], entries[0]["applied_at"], bad) == (
        "Acme",
        "Dev",
        "2026-11-03",
        [],
    )


def test_a_hash_line_is_never_the_header():
    entries, _ = history.parse_history("# Company,Title\nCompany,Title\nAcme,Dev")
    assert [e["company"] for e in entries] == ["Acme"]


def test_confirming_a_proposal_for_an_entry_added_by_hand_marks_it_done(ready):
    _first_job(ready)
    done = learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))
    lists.update_list(
        ready, ListChange(which="blacklist", action="add", kind="company", value="ACME"), "user"
    )
    report = learning.confirm_learning(ready, done["proposals"][0]["id"])
    assert report["status"] == "active"
    assert len(lists.get_lists(ready.conn)["blacklist"]) == 1
    with pytest.raises(SettingError, match="already applied"):
        learning.confirm_learning(ready, report["id"])


def test_the_change_and_the_proposals_status_commit_together(ready, monkeypatch):
    _first_job(ready)
    done = learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))
    real = learning._apply

    def apply_then_fail(store, row):
        real(store, row)
        raise SettingError("boom")

    monkeypatch.setattr(learning, "_apply", apply_then_fail)
    with pytest.raises(SettingError, match="boom"):
        learning.confirm_learning(ready, done["proposals"][0]["id"])
    assert lists.get_lists(ready.conn)["blacklist"] == []
    assert learning.list_learned(ready.conn, None, None)[0]["status"] == "proposed"


def test_refusing_a_job_of_a_blacklisted_company_proposes_nothing(ready):
    _first_job(ready)
    lists.update_list(
        ready, ListChange(which="blacklist", action="add", kind="company", value="Acme"), "user"
    )
    assert learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))["proposals"] == []


async def test_a_bare_title_is_a_flag_only_and_a_different_employer_is_nothing(ready):
    applications.track(ready, TrackApplication(title="Rails Developer"))
    applications.track(ready, TrackApplication(company="Beta", title="Chef"))
    (nameless,) = await _stage(ready, [_job(1, title="Rails Developer", company=None)])
    assert nameless.set_aside is None and len(nameless.flags) == 1
    (other,) = await _stage(ready, [_job(2, title="Chef", company="Acme")])
    assert other.flags == [] and other.set_aside is None


def test_the_newest_application_for_a_job_speaks(ready):
    _first_job(ready)
    ready.conn.execute(
        "INSERT INTO applications (job_id, company, title, applied_at, current_status) VALUES "
        "(1, 'Acme', 'Dev', '2026-01-01', 'rejected'), (1, 'Acme', 'Dev', '2026-06-01', 'applied')"
    )
    history_ = applications.History(applications.load_applications(ready.conn), frozenset())
    message, aside = history_.message(_job(1, title="Other"))
    assert aside and message.code == "job.already_applied"


def test_since_includes_the_day_itself(ready):
    applications.track(ready, TrackApplication(company="A", title="B", applied_at="2026-11-01"))
    from datetime import date

    assert len(applications.list_applications(ready.conn, None, date(2026, 11, 1), None)) == 1
    assert applications.list_applications(ready.conn, None, date(2026, 11, 2), None) == []


def test_the_text_form_of_a_list_setting_parses_by_kind(ready):
    entries = parse_text("lists.blacklist", "company: Acme; keyword: x, y")
    assert [(e["kind"], e["value"]) for e in entries] == [
        ("company", "Acme"),
        ("keyword", "x"),
        ("keyword", "y"),
    ]
    set_setting(ready, "lists.blacklist", entries, "user")
    assert len(lists.get_lists(ready.conn)["blacklist"]) == 3


async def test_a_hard_filter_beats_the_whitelist(ready):
    _add(ready, "company", "USCo", which="whitelist")
    result = await _search(ready)
    assert not any(job["company"] == "USCo" for job in result["jobs"])
    assert result["set_aside"]['region restricted ("USA Only")'] == 1


def test_undoing_a_learned_entry_removes_just_that_entry_after_later_list_edits(ready):
    _first_job(ready)
    done = learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))
    learning.confirm_learning(ready, done["proposals"][0]["id"])
    _add(ready, "keyword", "gambling")
    (reverted,) = learning.revert_learning(ready, done["proposals"][0]["id"])
    assert reverted["status"] == "reverted"
    assert [e["value"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["gambling"]


def test_revert_all_changes_nothing_when_any_item_cannot_be_undone(ready):
    _first_job(ready)
    company = learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))
    floor = refuse_for_pay(ready, [60000, 50000, 52000])
    learning.confirm_learning(ready, floor["proposals"][0]["id"])
    learning.confirm_learning(ready, company["proposals"][0]["id"])
    set_setting(ready, "salary_floor", {"amount": 47000, "currency": "EUR"}, "user")
    with pytest.raises(SettingError, match="has changed since"):
        learning.revert_learning(ready, "all")
    assert [e["value"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["Acme"]
    assert [r["status"] for r in learning.list_learned(ready.conn, None, None)][-2:] == ["active", "active"]


async def test_facts_beat_the_whitelist_an_applied_job_is_set_aside_even_when_whitelisted(ready):
    _add(ready, "company", "Acme", which="whitelist")
    applications.track(ready, TrackApplication(company="Acme", title="Role 1", applied_at="2026-11-03"))
    (job,) = await _stage(ready, [_job(1)])
    assert job.set_aside.render() == 'already applied: "3 Nov via your history"'


async def test_a_platform_entry_matches_the_sources_display_name(store):
    from types import SimpleNamespace

    _add(store, "platform", "Toptal Jobs")
    (hit,) = await _stage(
        store, [_job(1, urls=["https://x.example/1"])], {"x": SimpleNamespace(name="Toptal Jobs")}
    )
    (miss,) = await _stage(store, [_job(2, urls=["https://x.example/2"])])
    assert hit.set_aside is not None and miss.set_aside is None
