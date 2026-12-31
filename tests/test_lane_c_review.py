import time
from datetime import date, timedelta
from importlib import import_module

import pytest
from pydantic import ValidationError
from support.stored import FETCHED, save_job, store_job
from test_lane_c import _search, refuse_for_pay

from wwft import applications, history, jobs, learning, lists, saved
from wwft.applications import TrackApplication
from wwft.contracts import ReasonCode
from wwft.employers import Resolver, employer_stage
from wwft.jobs import gender_forms
from wwft.learning import Refusal
from wwft.lists import ListChange
from wwft.packs import load_packs
from wwft.packs.localities import Gazetteer
from wwft.pipeline import Candidate, PipelineContext, set_aside_counts
from wwft.search import SearchFilters, _summary
from wwft.settings import SettingError, active_packs, current, set_setting, undo_change
from wwft.sources import Job
from wwft.sources.adzuna import Adzuna

MATCHERS = applications.Matchers(frozenset(), Gazetteer(load_packs(["it"])))


def _history(apps):
    return applications.History(apps, MATCHERS, gender_forms([]), frozenset(), 180)


def _job(job_id=1, urls=(), **fields):
    job = {
        "id": job_id,
        "title": f"Role {job_id}",
        "company": "Acme",
        "location": "Milano",
        "description": "text",
    }
    return (
        job
        | fields
        | {"listings": [{"source": "x", "source_id": url, "url": url, "fields": {}} for url in urls]}
    )


async def _stage(store, jobs, sources=None):
    ctx = PipelineContext(store, SearchFilters(), set(), None, [], sources or {})  # type: ignore[arg-type]
    return await lists.apply_lists(await employer_stage([Candidate(job) for job in jobs], ctx), ctx)


def _resolved(store, job):
    job["employer"] = Resolver.load(store.conn, active_packs(store.conn), {}).resolve(job)
    return job


def _add(store, kind, value, which="blacklist"):
    lists.update_list(store, ListChange(which=which, action="add", kind=kind, value=value))


@pytest.mark.parametrize("value", ["!!!", "---", "()"])
def test_a_list_value_without_letters_or_digits_is_refused(store, value):
    with pytest.raises(ValidationError):
        ListChange(which="blacklist", action="add", kind="company", value=value)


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


async def test_a_platform_entry_matches_the_source_id_never_the_url_host(store):
    for value in ("x", "jobs", "lever.co"):
        _add(store, "platform", value)
    jobs = [_job(1, urls=["https://x.example/1"]), _job(2, urls=["https://jobs.lever.co/acme/1"])]
    jobs[1]["listings"][0]["source"] = "lever"
    assert [bool(c.set_aside) for c in await _stage(store, jobs)] == [True, False]


async def test_the_lists_stage_adds_its_reason_after_another_stages(store):
    _add(store, "company", "Acme")
    ctx = PipelineContext(store, SearchFilters(), set(), None, [], {})  # type: ignore[arg-type]
    earlier = Candidate(_resolved(store, _job()), set_aside=[lists.Message.of("job.too_old", "old")])
    (kept,) = await lists.apply_lists([earlier], ctx)
    assert [reason.code for reason in kept.set_aside] == ["job.too_old", "job.blacklisted"]


async def test_a_job_set_aside_earlier_is_marked_duplicate_but_never_kept_as_the_original(store):
    ctx = PipelineContext(store, SearchFilters(), set(), None, [], {})  # type: ignore[arg-type]
    old = [lists.Message.of("job.too_old", "old")]
    first, second = (Candidate(_resolved(store, _job(n, title="Rails Developer"))) for n in (1, 2))
    second.set_aside = list(old)
    await lists.apply_lists([first, second], ctx)
    assert [m.code for m in second.set_aside] == ["job.too_old", "job.duplicate"]
    first, second = (Candidate(_resolved(store, _job(n, title="Rails Developer"))) for n in (1, 2))
    first.set_aside = list(old)
    await lists.apply_lists([first, second], ctx)
    assert second.set_aside == []


async def test_simple_duplicates_need_the_same_company_and_city(store):
    jobs = [
        _job(1, title="Rails Developer"),
        _job(2, title="Rails Developer (m/f/d)"),
        _job(3, title="Rails Developer", location="Roma"),
        _job(4, title="Rails Developer", company="Other"),
        _job(5, title="Chef"),
    ]
    result = await _stage(store, jobs)
    assert [c.set_aside[0].code if c.set_aside else None for c in result] == [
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
        ("Senior Dev", "Dev", True),
        ("Data Platform Support Engineer", "Data Platform Support Analyst", True),  # 3 of 5 words: 0.6
        ("Rails Developer", "Rails Developer Remote Europe", False),
        ("Rails Developer", "Rails", False),
    ],
)
def test_similar_titles_ignore_seniority_and_not_stack(first, second, same):
    assert _history([]).similar_titles(first, second) is same


def test_similar_titles_drop_gender_forms():
    assert not _history([]).similar_titles("Dottore/essa", "Dottore")
    history = applications.History([], MATCHERS, gender_forms(load_packs(["it"])), frozenset(), 180)
    assert history.similar_titles("Dottore/essa", "Dottore")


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
    named = {"company": "Acme", "title": "Dev", "location": None}
    assert applications.find_application(ready.conn, 1, named | {"title": "ignored"}) == row["id"]
    assert applications.find_application(ready.conn, 2, named) is None  # job 1's own
    assert applications.find_application(ready.conn, 2, named | {"title": "Ops"}) is None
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
        "salary_max, currency, pay_period) "
        "VALUES ('k', 'Dev', 'Acme', 'remote', 'd', 'x', 'x', 50000, 'EUR', 'year')"
    )
    store.conn.commit()


def test_confirming_a_floor_proposal_refuses_when_the_floor_changed_since(ready):
    done = refuse_for_pay(ready, [60000, 50000, 52000])
    set_setting(ready, "salary_floor", {"amount": 47000, "currency": "EUR"}, "user")
    with pytest.raises(SettingError, match="changed since"):
        learning.confirm_learning(ready, done["proposals"][0]["id"])
    assert current(ready.conn, "salary_floor")["amount"] == 47000


def test_revert_all_reverts_every_active_item_and_a_second_revert_is_refused(ready):
    _stored_job(ready)
    first = learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))
    second = learning.record_refusal(ready, Refusal(job_id=1, reasons=["sector"], text="gambling"))
    learning.confirm_learning(ready, second["proposals"][0]["id"])  # rule 2 first, then rule 1
    learning.confirm_learning(ready, first["proposals"][0]["id"])
    done = learning.revert_learning(ready, "all")
    assert [r["status"] for r in done] == ["reverted", "reverted"]
    assert sorted(r["id"] for r in done) == [first["proposals"][0]["id"], second["proposals"][0]["id"]]
    assert lists.get_lists(ready.conn)["blacklist"] == []
    with pytest.raises(SettingError, match="is already reverted"):
        learning.revert_learning(ready, first["proposals"][0]["id"])
    assert learning.revert_learning(ready, "all") == []


async def test_a_title_only_match_is_a_possible_duplicate_flag_not_a_set_aside(ready):
    rails = TrackApplication(title="Rails Developer", location="Milano", applied_at="2026-11-03")
    applications.track(ready, rails)
    result = await _stage(ready, [_job(1, title="Senior Rails Developer"), _job(2, title="Chef")])
    assert result[0].set_aside == []
    assert [flag.render() for flag in result[0].flags] == [
        'Possible duplicate: on 3 Nov you applied to "Rails Developer" (no company recorded)'
    ]
    assert result[1].flags == []
    applications.track(
        ready,
        TrackApplication(company="Beta", title="Ops Engineer", location="Milano", applied_at="2026-11-04"),
    )
    (nameless,) = await _stage(ready, [_job(3, title="Ops Engineer", company=None)])
    assert nameless.set_aside == [] and nameless.flags == []
    (same,) = await _stage(ready, [_job(4, title="Ops Engineer", company="Beta Srl")])
    assert same.set_aside[0].render() == "already applied on 4 Nov via your history"


async def _possible(store, title, location="Milano"):
    (shown,) = await _stage(store, [_job(1, title=title, location=location)])
    return [flag.code for flag in shown.flags]


@pytest.mark.parametrize("location", ["Roma", "Remoto", None])
async def test_a_title_only_match_in_another_or_an_unknown_city_is_no_possible_duplicate(ready, location):
    rails = TrackApplication(title="Rails Developer", location="Milano", applied_at="2026-11-03")
    applications.track(ready, rails)
    assert await _possible(ready, "Rails Developer") == ["job.possible_duplicate"]
    assert await _possible(ready, "Rails Developer", location) == []


@pytest.mark.parametrize(
    "location", ["Italia", "Remoto", "Lombardia", "Provincia di Milano", "Lomellina", "Milano e provincia"]
)
async def test_a_place_that_is_no_municipality_on_both_sides_is_no_possible_duplicate(ready, location):
    rails = TrackApplication(title="Rails Developer", location=location, applied_at="2026-11-03")
    applications.track(ready, rails)
    assert await _possible(ready, "Rails Developer", location) == []


@pytest.mark.parametrize(
    "title",
    [
        "Impiegato amministrativo", "Impiegata amministrativa", "Addetto/a vendite", "Addetta vendite",
        "Addetto/a alle vendite", "Addetta alle vendite", "Magazziniere (m/f)", "Magazziniera", "Commessa",
        "Operaia generica", "Addetta alle pulizie", "Addetto/a pulizie", "Addetta pulizie",
    ],
)  # fmt: skip
async def test_a_generic_title_is_no_possible_duplicate(ready, title):
    track = TrackApplication(title=title, location="Milano", applied_at="2026-11-03")
    applications.track(ready, track)
    assert await _possible(ready, title) == []


@pytest.mark.parametrize(
    ("applied", "shown"),
    [
        ("Impiegato amministrativo contabile", "Impiegato amministrativo"),
        ("Impiegato amministrativo", "Impiegato amministrativo contabile"),
    ],
)
async def test_a_generic_title_on_either_side_is_no_possible_duplicate_of_a_close_one(ready, applied, shown):
    applications.track(ready, TrackApplication(title=applied, location="Milano", applied_at="2026-11-03"))
    assert await _possible(ready, shown) == []
    assert await _possible(ready, "Impiegato contabile amministrativo") == (
        ["job.possible_duplicate"] if applied.endswith("contabile") else []
    )


async def test_a_generic_title_at_the_same_employer_is_still_already_applied(ready):
    acme = TrackApplication(company="Acme", title="Magazziniere", location="Milano", applied_at="2026-11-03")
    applications.track(ready, acme)
    here, there = await _stage(
        ready, [_job(1, title="Magazziniere"), _job(2, title="Magazziniere", location="Roma")]
    )
    assert here.set_aside[0].code == "job.already_applied"
    assert [flag.code for flag in there.flags] == ["job.applied_same_role_elsewhere"]


def _days_ago(days):
    return f"{date.today() - timedelta(days=days)}T00:00:00+00:00"


def _seen(store, title, times, seen_at):
    for n in range(times):
        url = f"https://www.adzuna.it/details/seen-{n}"
        store_job(
            store, "adzuna", seen_at=seen_at, source_id=f"seen-{n}", url=url, title=title, company=f"F{n}"
        )


@pytest.mark.parametrize(
    ("times", "per_week", "seen_at", "codes"),
    [
        (11, None, FETCHED, []),
        (10, None, FETCHED, ["job.possible_duplicate"]),
        (11, 11, FETCHED, ["job.possible_duplicate"]),
        (3, 2, FETCHED, []),
        (11, None, _days_ago(7), []),
        (11, None, _days_ago(8), ["job.possible_duplicate"]),
    ],
)
async def test_a_title_seen_more_than_generic_title_per_week_times_this_week_is_no_possible_duplicate(
    ready, times, per_week, seen_at, codes
):
    if per_week:
        set_setting(ready, "applications.generic_title_per_week", per_week, "user")
    applications.track(
        ready, TrackApplication(title="Rails Developer", location="Milano", applied_at="2026-11-03")
    )
    _seen(ready, "Sr. Rails Developer", times, seen_at)
    assert await _possible(ready, "Rails Developer") == codes


async def test_a_title_first_seen_long_ago_and_seen_again_this_week_counts(ready):
    rails = TrackApplication(title="Rails Developer", location="Milano", applied_at="2026-11-03")
    applications.track(ready, rails)
    _seen(ready, "Rails Developer", 11, _days_ago(30))
    _seen(ready, "Rails Developer", 11, FETCHED)
    assert (
        ready.conn.execute("SELECT count(*) FROM jobs WHERE first_seen_at < ?", (_days_ago(8),)).fetchone()[0]
        == 11
    )
    assert await _possible(ready, "Rails Developer") == []


def test_generic_title_per_week_is_at_least_one(ready):
    with pytest.raises(SettingError):
        set_setting(ready, "applications.generic_title_per_week", 0, "user")


def test_tracking_the_old_status_again_reverses_a_status_change_and_deletes_nothing(ready):
    applications.track(ready, TrackApplication(company="A", title="B"))
    moved = applications.track(ready, TrackApplication(company="A", title="B", status="interviewing"))
    assert "change_id" not in moved
    back = applications.track(ready, TrackApplication(company="A", title="B", status="applied"))
    assert back["current_status"] == "applied"
    assert [e["status"] for e in back["history"]] == ["applied", "interviewing", "applied"]
    assert (
        ready.conn.execute(
            "SELECT count(*) FROM preference_changes WHERE field LIKE 'application%'"
        ).fetchone()[0]
        == 0
    )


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
    assert item["status"] == "active" and item["what"] == (
        "moved your old deal_breakers, platform_denylist into your blacklist: gambling, toptal"
    )
    assert {e["source"] for e in lists.get_lists(ready.conn)["blacklist"]} == {"migration"}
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
    lists.update_list(ready, ListChange(which="blacklist", action="add", kind="company", value="Acme"))
    assert [e["value"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["gambling", "Acme"]
    (item,) = learning.list_learned(ready.conn, None, "migration")
    assert item["evidence"]["skipped"] == ["!!!"]


def test_the_migration_moves_each_layers_old_keys_into_that_layers_blacklist(ready):
    saved.create_profile(ready, "it")
    _old_prefs(ready, **{"deal_breakers": '["gambling"]', "profile:it/deal_breakers": '["casino"]'})
    _migrate(ready)
    left = ready.conn.execute("SELECT field FROM preferences WHERE field LIKE '%deal_breakers'").fetchall()
    assert left == []
    assert [e["value"] for e in lists.layer_lists(ready.conn, "profile:it")["blacklist"]] == ["casino"]
    assert [e["value"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["gambling"]
    assert len(learning.list_learned(ready.conn, None, "migration")) == 2


async def test_a_company_entry_hides_only_the_whole_name_and_says_nothing_of_a_longer_one(ready):
    _add(ready, "company", "Prima S.p.A.")
    jobs = [_job(1, company="Prima Srl"), _job(2, company="Prima Industrie SpA")]
    exact, longer = await _stage(ready, jobs)
    assert exact.set_aside != [] and longer.set_aside == [] and longer.flags == []


async def test_an_entry_made_only_of_a_legal_form_matches_no_company(store):
    _add(store, "company", "S.p.A.")
    (job,) = await _stage(store, [_job(1, company="Acme S.p.A.")])
    assert job.set_aside == [] and job.flags == []


async def test_a_keyword_is_a_whole_word(store):
    _add(store, "keyword", "script")
    result = await _stage(store, [_job(1, description="javascript"), _job(2, description="a script here")])
    assert [bool(c.set_aside) for c in result] == [False, True]


async def test_a_duplicate_names_the_job_it_repeats(ready):
    jobs = [
        _job(n, title=f"{t} Engineer{x}")
        for n, (t, x) in enumerate([("Rails", ""), ("Rails", " (m/f/d)"), ("Ops", ""), ("Ops", " (m/f/d)")])
    ]
    summary = _summary(set_aside_counts(await _stage(ready, jobs)))
    assert summary == {"duplicate of job 0: Rails Engineer": 1, "duplicate of job 2: Ops Engineer": 1}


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


def test_confirming_a_proposal_for_an_entry_added_by_hand_since_is_refused_and_changes_nothing(ready):
    _first_job(ready)
    done = learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))
    lists.update_list(ready, ListChange(which="blacklist", action="add", kind="company", value="ACME"))
    with pytest.raises(SettingError, match="already on your blacklist"):
        learning.confirm_learning(ready, done["proposals"][0]["id"])
    assert [r["status"] for r in learning.list_learned(ready.conn, None, None)] == ["proposed"]
    with pytest.raises(SettingError, match="is not applied"):
        learning.revert_learning(ready, done["proposals"][0]["id"])
    assert [e["source"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["user"]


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
    lists.update_list(ready, ListChange(which="blacklist", action="add", kind="company", value="Acme"))
    assert learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))["proposals"] == []


async def test_a_job_with_no_company_matches_no_application_by_title_nor_another_employer(ready):
    applications.track(ready, TrackApplication(title="Rails Developer"))
    applications.track(ready, TrackApplication(company="Beta", title="Chef"))
    (nameless,) = await _stage(ready, [_job(1, title="Rails Developer", company=None)])
    assert nameless.set_aside == [] and nameless.flags == []
    (other,) = await _stage(ready, [_job(2, title="Chef", company="Acme")])
    assert other.flags == [] and other.set_aside == []


def test_the_newest_application_for_a_job_speaks(ready):
    _first_job(ready)
    ready.conn.execute(
        "INSERT INTO applications (job_id, company, title, applied_at, current_status) VALUES "
        "(1, 'Acme', 'Dev', '2026-01-01', 'rejected'), (1, 'Acme', 'Dev', '2026-06-01', 'applied')"
    )
    history_ = _history(applications.load_applications(ready.conn))
    message, aside = history_.message(_resolved(ready, _job(1, title="Other")))
    assert aside and message.code == "job.already_applied"


def test_since_includes_the_day_itself(ready):
    applications.track(ready, TrackApplication(company="A", title="B", applied_at="2026-11-01"))
    from datetime import date

    assert len(applications.list_applications(ready.conn, None, date(2026, 11, 1), None)) == 1
    assert applications.list_applications(ready.conn, None, date(2026, 11, 2), None) == []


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


def test_a_floor_you_changed_since_shows_reverted_and_revert_all_leaves_it(ready):
    _first_job(ready)
    company = learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))
    floor = refuse_for_pay(ready, [60000, 50000, 52000])
    learning.confirm_learning(ready, floor["proposals"][0]["id"])
    learning.confirm_learning(ready, company["proposals"][0]["id"])
    set_setting(ready, "salary_floor", {"amount": 47000, "currency": "EUR"}, "user")
    assert [r["status"] for r in learning.list_learned(ready.conn, None, None)][-2:] == ["active", "reverted"]
    assert [r["id"] for r in learning.revert_learning(ready, "all")] == [company["proposals"][0]["id"]]
    assert current(ready.conn, "salary_floor")["amount"] == 47000
    assert lists.get_lists(ready.conn)["blacklist"] == []


async def test_facts_beat_the_whitelist_an_applied_job_is_set_aside_even_when_whitelisted(ready):
    _add(ready, "company", "Acme", which="whitelist")
    applications.track(
        ready, TrackApplication(company="Acme", title="Role 1", location="Milano", applied_at="2026-11-03")
    )
    (job,) = await _stage(ready, [_job(1)])
    assert job.set_aside[0].render() == "already applied on 3 Nov via your history"


async def test_a_platform_entry_matches_the_sources_display_name(store):
    from types import SimpleNamespace

    _add(store, "platform", "Toptal Jobs")
    (hit,) = await _stage(
        store, [_job(1, urls=["https://x.example/1"])], {"x": SimpleNamespace(name="Toptal Jobs", ats=None)}
    )
    (miss,) = await _stage(store, [_job(2, urls=["https://x.example/2"])])
    assert hit.set_aside != [] and miss.set_aside == []


def _job_with_listing(store, job_id, city):
    store.conn.execute(
        "INSERT INTO jobs (id, dedupe_key, title, company, location, remote, description, first_seen_at, "
        "last_seen_at) VALUES (?, ?, 'Dev', 'Acme', ?, 'onsite', 'd', 'x', 'x')",
        (job_id, f"k{job_id}", city),
    )
    store.conn.execute(
        "INSERT INTO job_sources (job_id, source, source_id, scope, url, raw, first_seen_at, last_seen_at) "
        "VALUES (?, 'adzuna', ?, 'it', 'https://x.example', '{}', 'x', 'x')",
        (job_id, str(job_id)),
    )
    store.conn.commit()


def test_a_second_job_with_the_same_title_is_its_own_application(ready):
    _job_with_listing(ready, 1, "Milano")
    _job_with_listing(ready, 2, "Roma")
    applications.track(ready, TrackApplication(job_id=1, applied_at="2026-11-01", status="interviewing"))
    applications.track(ready, TrackApplication(job_id=2, applied_at="2026-12-01"))
    rows = ready.conn.execute("SELECT job_id, applied_at, current_status FROM applications ORDER BY id")
    assert [tuple(r) for r in rows] == [(1, "2026-11-01", "interviewing"), (2, "2026-12-01", "applied")]


def test_a_repost_of_an_application_tracked_by_job_is_already_applied(ready):
    app = {
        "id": 1,
        "job_id": 1,
        "company": "Acme",
        "title": "Rails Developer",
        "via": "Adzuna",
        "location": "Milano",
        "job_location": "Milano",
        "country": None,
        "listings": None,
        "description": None,
    }
    found = _history([app | {"applied_at": "2026-11-03", "current_status": "applied"}])
    message, aside = found.message(_resolved(ready, _job(2, title="Rails Developer (m/f/d)")))
    assert aside and message.render() == "already applied on 3 Nov via Adzuna"


def test_the_floor_takes_the_newest_three_qualifying_refusals_and_names_their_jobs(ready):
    (proposal,) = refuse_for_pay(ready, [60000, 50000, 30000, 52000])["proposals"]
    assert 'set salary_floor to {"amount": 51000' in proposal["proposal"]
    (item,) = learning.list_learned(ready.conn, None, "setting")
    ids = ready.conn.execute("SELECT id FROM jobs WHERE salary_max IN (60000, 50000, 52000) ORDER BY id DESC")
    assert item["evidence"]["job_ids"] == [r["id"] for r in ids]


@pytest.mark.parametrize(
    ("pays", "lower", "days_ago", "expected"),
    [
        ([45000, 50000, 52000], None, 0, (46000, 52000)),  # at the floor counts
        ([80000, 60000, 50000, 52000], None, 0, (51000, 60000)),  # the newest three
        ([60000, 50000, 52000], 40000, 0, (51000, 60000)),  # the upper figure
        ([60000, 50000, 52000], None, 89.96, (51000, 60000)),  # within 90 days
    ],
)
def test_floor_boundaries(ready, pays, lower, days_ago, expected):
    proposal = refuse_for_pay(ready, pays, days_ago=days_ago, lower=lower)["proposals"][-1]["proposal"]
    assert f'"amount": {expected[0]}' in proposal and f"paid {expected[1]}" in proposal


def test_a_refused_company_with_no_letters_proposes_nothing_and_the_refusal_is_kept(ready):
    _first_job(ready, company="—")
    done = learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))
    assert done["proposals"] == [] and ready.conn.execute("SELECT count(*) FROM feedback").fetchone()[0] == 1


@pytest.mark.parametrize(
    "csv_rows", ["company,title\nAcme,  \nBeta,Dev\n", "company,title\n  ,Dev\nBeta,Dev\n"]
)
def test_a_blank_company_or_title_cell_is_unreadable_and_the_rest_imports(ready, csv_rows):
    done = history.import_history(ready, csv_rows)
    assert done["imported"] == 1 and len(done["unreadable"]) == 1
    assert [a["company"] for a in applications.load_applications(ready.conn)] == ["Beta"]


def test_the_migration_removes_an_unknown_deal_breakers_row_and_gives_each_entry_its_reason(ready):
    ready.conn.execute(
        "INSERT INTO preferences (field, value, source, updated_at) VALUES ('profile:x/deal_breakers', NULL, "
        "'unknown', 'x'), ('deal_breakers', '[\"gambling\"]', 'user', 'x')"
    )
    _migrate(ready)
    assert (
        ready.conn.execute("SELECT count(*) FROM preferences WHERE field LIKE '%deal_breakers'").fetchone()[0]
        == 0
    )
    assert [e["reason"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["from your old deal_breakers"]


async def test_each_lane_c_message_has_its_own_code(ready):
    from wwft.contracts import ReasonCode

    _add(ready, "company", "Acme", which="whitelist")
    applications.track(ready, TrackApplication(title="Role 1", location="Milano", applied_at="2026-11-03"))
    (job,) = await _stage(ready, [_job(1)])
    codes = [flag.code.removeprefix("job.") for flag in job.flags]
    assert codes == [ReasonCode.WHITELISTED, ReasonCode.POSSIBLE_DUPLICATE]


def test_a_setting_value_with_no_letters_or_digits_is_refused(store):
    with pytest.raises(SettingError):
        set_setting(store, "locations", ["!!!"], "user")


def test_a_migration_item_reverts_after_a_later_list_edit_and_keeps_that_edit(ready):
    _old_prefs(ready, deal_breakers='["gambling"]')
    _migrate(ready)
    _add(ready, "keyword", "casino")
    assert [r["status"] for r in learning.revert_learning(ready, "all")] == ["reverted"]
    assert [e["value"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["casino"]


def test_a_confirmed_floor_is_stored_as_learned_and_a_second_revert_is_refused(ready):
    (proposal,) = refuse_for_pay(ready, [60000, 50000, 52000])["proposals"]
    learning.confirm_learning(ready, proposal["id"])
    source = ready.conn.execute("SELECT source FROM preferences WHERE field = 'salary_floor'").fetchone()[0]
    assert source == "learned"
    learning.revert_learning(ready, proposal["id"])
    with pytest.raises(SettingError, match="is already reverted"):
        learning.revert_learning(ready, proposal["id"])
    with pytest.raises(SettingError, match="is already reverted"):
        learning.confirm_learning(ready, proposal["id"])


async def test_lists_are_the_union_of_the_active_layers_and_get_list_names_each_entrys_layer(ready):
    from wwft.layers import LayerError, using

    saved.create_profile(ready, "it")
    _add(ready, "company", "Acme")
    beta = ListChange(which="blacklist", action="add", kind="company", value="Beta", layer="profile:it")
    lists.update_list(ready, beta)
    with pytest.raises(LayerError):
        lists.update_list(ready, beta.model_copy(update={"layer": "profile:x"}))
    assert [bool(c.set_aside) for c in await _stage(ready, [_job(1), _job(2, company="Beta")])] == [
        True,
        False,
    ]
    with using(["profile:it"]):
        assert [bool(c.set_aside) for c in await _stage(ready, [_job(1), _job(2, company="Beta")])] == [
            True,
            True,
        ]
    saved.set_active_profile(ready, "it")
    shown = lists.lists_in_effect(ready.conn, None, None)["blacklist"]
    assert [(e["value"], e["layer"]) for e in shown] == [("Acme", "global"), ("Beta", "profile:it")]
    with pytest.raises(LayerError):
        lists.lists_in_effect(ready.conn, "typo", None)
    assert not any(name.startswith("lists.") for name in saved.get_config(ready.conn, None, None))


def test_updating_by_name_after_tracking_by_job_updates_that_application_unless_there_are_several(ready):
    _job_with_listing(ready, 1, "Milano")
    applications.track(ready, TrackApplication(job_id=1))
    applications.track(ready, TrackApplication(company="Acme", title="Dev", status="interviewing"))
    rows = ready.conn.execute("SELECT job_id, current_status FROM applications").fetchall()
    assert [tuple(r) for r in rows] == [(1, "interviewing")]
    _job_with_listing(ready, 2, "Roma")
    applications.track(ready, TrackApplication(job_id=2))
    with pytest.raises(SettingError, match="2 jobs titled Dev at Acme"):
        applications.track(ready, TrackApplication(company="Acme", title="Dev", status="offer"))
    with pytest.raises(SettingError, match="2 jobs titled Dev at Acme"):
        applications.track(ready, TrackApplication(company="Acme", title="Dev", notes="call"))
    applications.track(ready, TrackApplication(company="Acme", title="Ops"))  # nothing matches: a new one
    rows = ready.conn.execute("SELECT job_id, title FROM applications ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [(1, "Dev"), (2, "Dev"), (None, "Ops")]


def test_several_job_linked_matches_with_no_company_are_named_as_such(ready):
    for job_id in (1, 2):
        _job_with_listing(ready, job_id, "Milano")
    ready.conn.execute("UPDATE jobs SET company = NULL")
    ready.conn.commit()
    for job_id in (1, 2):
        applications.track(ready, TrackApplication(job_id=job_id))
    with pytest.raises(SettingError, match="2 jobs titled Dev with no company"):
        applications.track(ready, TrackApplication(title="Dev", status="offer"))


def test_a_blank_title_or_a_legal_form_only_company_entry_is_refused(ready):
    with pytest.raises(ValidationError):
        TrackApplication(company="Acme", title="   ")
    with pytest.raises(SettingError, match="only a legal form"):
        _add(ready, "company", "S.r.l.")
    with pytest.raises(SettingError, match="only a legal form"):
        _add(ready, "agency", "S.r.l.")


def test_a_learned_entry_you_removed_shows_reverted_and_your_own_entry_stays(ready):
    _first_job(ready)
    done = learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))
    learning.confirm_learning(ready, done["proposals"][0]["id"])
    removal = ListChange(which="blacklist", action="remove", kind="company", value="Acme")
    lists.update_list(ready, removal)
    lists.update_list(ready, removal.model_copy(update={"action": "add", "reason": "mine"}))
    (item,) = learning.list_learned(ready.conn, None, None)
    assert item["status"] == "reverted" and "undo" not in item
    with pytest.raises(SettingError, match="already reverted"):
        learning.revert_learning(ready, done["proposals"][0]["id"])
    assert learning.revert_learning(ready, "all") == []
    assert [e["reason"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["mine"]


def test_refusing_the_same_job_three_times_proposes_no_floor(ready):
    _stored_job(ready)
    ready.conn.execute("UPDATE jobs SET salary_max = 60000")
    for _ in range(3):
        done = learning.record_refusal(ready, Refusal(job_id=1, reasons=["salary_too_low"]))
    assert done["proposals"] == []


def test_the_floor_proposal_reads_and_sets_the_active_profiles_floor(ready):
    saved.create_profile(ready, "it")
    set_setting(ready, "profile:it/salary_floor", {"amount": 55000, "currency": "EUR"}, "user")
    saved.set_active_profile(ready, "it")
    (proposal,) = refuse_for_pay(ready, [70000, 60000, 62000])["proposals"]
    learning.confirm_learning(ready, proposal["id"])
    assert current(ready.conn, "salary_floor") == {"amount": 45000, "currency": "EUR"}
    stored = ready.conn.execute("SELECT value FROM preferences WHERE field = 'profile:it/salary_floor'")
    assert stored.fetchone()[0] == '{"amount": 61000, "currency": "EUR"}'


def test_revert_all_undoes_two_floors_newest_first_and_skips_one_undone_by_hand(ready):
    first = refuse_for_pay(ready, [60000, 50000, 52000])["proposals"][0]
    learning.confirm_learning(ready, first["id"])
    second = refuse_for_pay(ready, [70000, 65000, 66000])["proposals"][0]
    learning.confirm_learning(ready, second["id"])
    assert [r["id"] for r in learning.revert_learning(ready, "all")] == [second["id"], first["id"]]
    assert current(ready.conn, "salary_floor")["amount"] == 45000
    third = refuse_for_pay(ready, [80000, 81000, 82000])["proposals"][0]
    learning.confirm_learning(ready, third["id"])
    undo_change(ready, ready.conn.execute("SELECT max(id) FROM preference_changes").fetchone()[0])
    assert learning.revert_learning(ready, "all") == []


def test_duplicate_old_deal_breakers_make_one_entry_and_a_notice(ready):
    from wwft.db import pop_notices

    _old_prefs(ready, deal_breakers='["gambling", "Gambling"]')
    _migrate(ready)
    assert [e["value"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["gambling"]
    assert pop_notices(ready.conn) == {"lists.migrated": ["gambling"]}


async def test_the_next_search_announces_the_migrated_entries(ready):
    _old_prefs(ready, deal_breakers='["gambling"]')
    _migrate(ready)
    assert (
        "Moved from your old settings into your blacklist: gambling" in (await _search(ready))["notices"][0]
    )


def test_setup_asks_for_blacklist_entries_through_update_list(ready):
    from wwft.onboarding import setup_guide

    assert "update_list" in setup_guide(ready)["blacklist"]


def _search_layer_entries_go_with_the_search(store):
    saved.save_search(store, "s", SearchFilters())
    lists.update_list(
        store, ListChange(which="blacklist", action="add", kind="keyword", value="casino", layer="search:s")
    )
    _add(store, "keyword", "gambling")
    saved.delete_saved_search(store, "s")
    saved.save_search(store, "s", SearchFilters())
    assert [e["value"] for e in lists.lists_in_effect(store.conn, None, "s")["blacklist"]] == ["gambling"]


def test_deleting_a_saved_search_deletes_its_list_entries_on_a_fresh_install(ready):
    _search_layer_entries_go_with_the_search(ready)


def test_deleting_a_saved_search_deletes_its_list_entries_after_an_upgrade(ready, monkeypatch, tmp_path):
    import sqlite3

    from wwft import db
    from wwft.settings import Store

    every = db.migrations()
    conn = sqlite3.connect(tmp_path / "old.db")
    conn.row_factory = sqlite3.Row
    monkeypatch.setattr(
        db, "migrations", lambda: [m for m in every if m[0] not in (14, 200, 201, 202, 203, 251)]
    )
    db.migrate(conn)
    monkeypatch.setattr(db, "migrations", lambda: every)
    db.migrate(conn)
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'saved_search_list_entries'").fetchone()
    _search_layer_entries_go_with_the_search(Store(conn, ready.paths))
    conn.close()


def test_a_learned_floor_undone_and_redone_by_hand_is_active_and_reverts(ready):
    (proposal,) = refuse_for_pay(ready, [60000, 50000, 52000])["proposals"]
    learning.confirm_learning(ready, proposal["id"])
    last = lambda: ready.conn.execute("SELECT max(id) FROM preference_changes").fetchone()[0]  # noqa: E731
    undo_change(ready, last())
    assert learning.list_learned(ready.conn, None, None)[0]["status"] == "reverted"
    undo_change(ready, last())
    assert learning.list_learned(ready.conn, None, None)[0]["status"] == "active"
    assert [r["status"] for r in learning.revert_learning(ready, "all")] == ["reverted"]
    assert current(ready.conn, "salary_floor")["amount"] == 45000


def test_reverting_a_migration_never_deletes_another_items_entry(ready):
    _old_prefs(ready, deal_breakers='["Epsilon"]')
    _migrate(ready)
    lists.update_list(ready, ListChange(which="blacklist", action="remove", kind="keyword", value="Epsilon"))
    _first_job(ready)
    done = learning.record_refusal(ready, Refusal(job_id=1, reasons=["sector"], text="Epsilon"))
    learning.confirm_learning(ready, done["proposals"][0]["id"])
    migration, sector = learning.list_learned(ready.conn, None, None)
    assert (migration["status"], sector["status"]) == ("reverted", "active")
    with pytest.raises(SettingError, match="already reverted"):
        learning.revert_learning(ready, migration["id"])
    assert [e["source"] for e in lists.get_lists(ready.conn)["blacklist"]] == ["learned"]


def test_the_migration_names_only_the_keys_it_moved_and_each_layer_once(ready):
    from wwft.db import pop_notices

    saved.create_profile(ready, "it")
    _old_prefs(
        ready,
        **{
            "deal_breakers": '["gambling"]',
            "profile:it/deal_breakers": '["gambling", "casino"]',
            "profile:it/platform_denylist": '["toptal"]',
        },
    )
    _migrate(ready)
    first, second = learning.list_learned(ready.conn, None, "migration")
    assert first["what"] == "moved your old deal_breakers into your blacklist: gambling"
    assert second["what"] == (
        "moved your old deal_breakers, platform_denylist into your blacklist: "
        "gambling (profile it), casino (profile it), toptal (profile it)"
    )
    assert pop_notices(ready.conn)["lists.migrated"] == [
        "gambling", "gambling (profile it)", "casino (profile it)", "toptal (profile it)",
    ]  # fmt: skip


def test_a_repeated_kind_adds_to_its_list():
    from wwft.settings import groups

    assert groups("how")("company: Acme; company: Beta; keyword: a, b") == {
        "company": ["Acme", "Beta"], "keyword": ["a", "b"],
    }  # fmt: skip


def test_notes_then_a_status_by_name_both_go_to_the_application_tracked_by_job(ready):
    _job_with_listing(ready, 1, "Milano")
    applications.track(ready, TrackApplication(job_id=1))
    applications.track(ready, TrackApplication(company="Acme", title="Dev", notes="recruiter call Monday"))
    applications.track(ready, TrackApplication(company="Acme", title="Dev", status="interviewing"))
    rows = ready.conn.execute("SELECT job_id, current_status, notes FROM applications").fetchall()
    assert [tuple(r) for r in rows] == [(1, "interviewing", "recruiter call Monday")]


def test_only_the_newest_item_holding_the_current_value_is_active(ready):
    first = refuse_for_pay(ready, [60000, 50000, 52000])["proposals"][0]
    learning.confirm_learning(ready, first["id"])
    set_setting(ready, "salary_floor", {"amount": 40000, "currency": "EUR"}, "user")
    learning.record_refusal(ready, Refusal(job_id=3, reasons=["salary_too_low"]))
    second = learning.list_learned(ready.conn, None, "setting")[-1]
    learning.confirm_learning(ready, second["id"])
    assert [r["status"] for r in learning.list_learned(ready.conn, None, "setting")] == ["reverted", "active"]
    with pytest.raises(SettingError, match="already reverted"):
        learning.revert_learning(ready, first["id"])
    assert [r["id"] for r in learning.revert_learning(ready, "all")] == [second["id"]]
    assert current(ready.conn, "salary_floor")["amount"] == 40000


def test_revert_all_goes_newest_first(ready):
    _first_job(ready)
    company = learning.record_refusal(ready, Refusal(job_id=1, reasons=["company"]))["proposals"][0]
    floor = refuse_for_pay(ready, [60000, 50000, 52000])["proposals"][0]
    learning.confirm_learning(ready, company["id"])
    report = learning.confirm_learning(ready, floor["id"])
    assert report["diff"]["before"] == {"amount": 45000, "currency": "EUR"}
    assert [r["id"] for r in learning.revert_learning(ready, "all")] == [floor["id"], company["id"]]


def test_one_value_in_both_old_keys_is_announced_once(ready):
    from wwft.db import pop_notices

    _old_prefs(ready, deal_breakers='["toptal"]', platform_denylist='["toptal"]')
    _migrate(ready)
    (item,) = learning.list_learned(ready.conn, None, "migration")
    assert item["what"] == "moved your old deal_breakers, platform_denylist into your blacklist: toptal"
    assert pop_notices(ready.conn) == {"lists.migrated": ["toptal"]}


def test_a_layer_where_nothing_moves_leaves_no_learning_item(ready):
    _old_prefs(ready, deal_breakers='["!!!"]')
    _migrate(ready)
    assert ready.conn.execute("SELECT count(*) FROM learned_rules").fetchone()[0] == 0
    assert learning.list_learned(ready.conn, None, None) == []


async def test_the_same_employer_and_title_in_another_city_is_flagged_not_set_aside(ready):
    applications.track(
        ready, TrackApplication(company="Acme", title="Dev", location="Bergamo (BG)", applied_at="2026-11-03")
    )
    milano, bergamo = await _stage(ready, [_job(1, title="Dev"), _job(2, title="Dev", location="Bergamo")])
    assert milano.set_aside == []
    assert [flag.render() for flag in milano.flags] == ["You applied to the same role in Bergamo on 3 Nov"]
    assert milano.flags[0].code == f"job.{ReasonCode.APPLIED_SAME_ROLE_ELSEWHERE}"
    assert bergamo.set_aside[0].render() == "already applied on 3 Nov via your history"


async def test_an_application_or_a_job_with_no_city_is_only_flagged(ready):
    applications.track(ready, TrackApplication(company="Acme", title="Dev", applied_at="2026-11-03"))
    applications.track(ready, TrackApplication(company="Beta", title="Ops", location="Roma"))
    unknown, nowhere = await _stage(
        ready, [_job(1, title="Dev"), _job(2, title="Ops", company="Beta", location=None)]
    )
    assert unknown.set_aside == [] and nowhere.set_aside == []
    assert [flag.render() for flag in unknown.flags] == ["You applied to the same role on 3 Nov"]
    assert nowhere.flags[0].code == "job.applied_same_role_elsewhere"


def test_tracking_by_job_records_the_jobs_location(ready):
    _job_with_listing(ready, 1, "Bergamo, Lombardia")
    row = applications.track(ready, TrackApplication(job_id=1, location="Roma"))
    assert row["location"] == "Bergamo, Lombardia"


def test_the_migration_gives_job_linked_applications_their_jobs_location(ready, monkeypatch, tmp_path):
    import sqlite3

    from wwft import db

    every = db.migrations()
    conn = sqlite3.connect(tmp_path / "old.db")
    conn.row_factory = sqlite3.Row
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] != 202])
    db.migrate(conn)
    conn.execute(
        "INSERT INTO jobs (id, dedupe_key, title, company, location, remote, description, first_seen_at, "
        "last_seen_at) VALUES (1, 'k', 'Dev', 'Acme', 'Bergamo', 'onsite', 'd', 'x', 'x')"
    )
    conn.execute(
        "INSERT INTO applications (job_id, company, title, current_status) VALUES "
        "(1, 'Acme', 'Dev', 'applied'), (NULL, 'Acme', 'Dev', 'applied')"
    )
    conn.commit()
    monkeypatch.setattr(db, "migrations", lambda: every)
    db.migrate(conn)
    assert [r["location"] for r in conn.execute("SELECT location FROM applications ORDER BY id")] == [
        "Bergamo",
        None,
    ]
    conn.close()


async def test_cities_compare_as_their_pack_names_them_and_the_newest_elsewhere_is_named(ready):
    applications.track(
        ready, TrackApplication(company="Acme", title="Dev", location="MILANO", applied_at="2026-11-03")
    )
    applications.track(
        ready, TrackApplication(company="Acme", title="Dev", location="Roma", applied_at="2026-11-05")
    )
    places = [
        "Milan, Lombardy, Italy",
        "Milano - Italia",
        "Lombardia, Milano",
        "milanò (MI)",
        "Remote - Milan",
    ]
    staged = await _stage(ready, [_job(n, title="Dev", location=where) for n, where in enumerate(places, 1)])
    assert [job.set_aside[0].render() for job in staged] == ["already applied on 3 Nov via your history"] * 5
    (torino,) = await _stage(ready, [_job(9, title="Dev", location="Torino")])
    assert [flag.render() for flag in torino.flags] == ["You applied to the same role in Roma on 5 Nov"]


async def test_a_place_the_pack_does_not_know_compares_folded(ready):
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="SESTO SAN GIOVANNI"))
    (job,) = await _stage(ready, [_job(1, title="Dev", location="Sesto San Giovanni (MI)")])
    assert job.set_aside != [] and job.set_aside[0].code == "job.already_applied"


async def test_no_city_on_either_side_is_only_flagged(ready):
    applications.track(ready, TrackApplication(company="Acme", title="Dev", applied_at="2026-11-03"))
    (job,) = await _stage(ready, [_job(1, title="Dev", location=None)])
    assert job.set_aside == []
    assert [flag.render() for flag in job.flags] == ["You applied to the same role on 3 Nov"]


def test_the_same_role_in_two_cities_is_two_applications_and_a_job_keeps_its_location(ready):
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="Milano"))
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="Bergamo"))
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="Milan", status="offer"))
    _job_with_listing(ready, 1, "Roma")
    applications.track(ready, TrackApplication(job_id=1))
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="Roma", notes="call"))
    rows = ready.conn.execute("SELECT job_id, location, current_status, notes FROM applications ORDER BY id")
    assert [tuple(r) for r in rows] == [
        (None, "Milano", "offer", None),
        (None, "Bergamo", "applied", None),
        (1, "Roma", "applied", "call"),
    ]


def test_an_imported_role_in_two_cities_imports_twice(ready):
    table = "company,title,city\nAcme,Dev,Milano\nAcme,Dev,Bergamo\nAcme,Dev,Milan\n"
    assert history.import_history(ready, table) == {"imported": 2, "skipped": 1, "unreadable": []}


async def test_a_homonym_abroad_is_not_the_pack_city(ready):
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="Venezia"))
    (job,) = await _stage(ready, [_job(1, title="Dev", location="Venice, CA")])
    assert job.set_aside == [] and job.flags[0].code == "job.applied_same_role_elsewhere"


def _rows(store, columns="job_id, location, current_status"):
    return [tuple(r) for r in store.conn.execute(f"SELECT {columns} FROM applications ORDER BY id")]


def test_by_name_without_a_city_updates_the_one_application_in_any_city(ready):
    _job_with_listing(ready, 1, "Milano")
    applications.track(ready, TrackApplication(job_id=1))
    applications.track(ready, TrackApplication(company="Acme", title="Dev", status="interviewing"))
    applications.track(ready, TrackApplication(company="Beta", title="QA", location="Roma"))
    applications.track(ready, TrackApplication(company="Beta", title="QA", status="offer"))
    assert _rows(ready) == [(1, "Milano", "interviewing"), (None, "Roma", "offer")]


def test_by_name_without_a_city_over_several_cities_is_refused(ready):
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="Milano"))
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="Roma"))
    with pytest.raises(SettingError, match="2 jobs titled Dev at Acme: name the one with its job_id or city"):
        applications.track(ready, TrackApplication(company="Acme", title="Dev", status="offer"))


def test_tracking_by_job_adopts_an_application_with_no_city_and_gives_it_the_jobs(ready):
    applications.track(ready, TrackApplication(company="Acme", title="Dev", status="interviewing"))
    _job_with_listing(ready, 1, "Milano")
    applications.track(ready, TrackApplication(job_id=1))
    assert _rows(ready) == [(1, "Milano", "interviewing")]


def test_an_import_row_without_a_city_skips_any_city_and_one_with_a_city_only_its_own(ready):
    applications.track(ready, TrackApplication(company="Beta", title="QA", location="Roma"))
    table = "company,title,city\nBeta,QA,\nBeta,QA,Milano\nBeta,QA,Rome\n"
    assert history.import_history(ready, table) == {"imported": 1, "skipped": 2, "unreadable": []}


def test_by_name_without_a_city_refuses_a_linked_and_an_unlinked_match(ready):
    _job_with_listing(ready, 1, "Milano")
    applications.track(ready, TrackApplication(job_id=1))
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="Roma"))
    with pytest.raises(SettingError, match="2 jobs titled Dev at Acme"):
        applications.track(ready, TrackApplication(company="Acme", title="Dev", status="offer"))


def test_a_named_city_prefers_its_own_application_to_one_with_no_city(ready):
    for where in ("Milano", "Roma"):
        applications.track(ready, TrackApplication(company="Acme", title="Dev", location=where))
    ready.conn.execute(  # one with no city, left by an import from before cities
        "INSERT INTO applications (company, title, current_status) VALUES ('Acme', 'Dev', 'applied')"
    )
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="Milan", status="offer"))
    assert _rows(ready) == [(None, "Milano", "offer"), (None, "Roma", "applied"), (None, None, "applied")]


def test_an_imported_city_row_skips_an_application_with_no_city(ready):
    applications.track(ready, TrackApplication(company="Acme", title="Dev"))
    table = "company,title,city\nAcme,Dev,Milano\n"
    assert history.import_history(ready, table) == {"imported": 0, "skipped": 1, "unreadable": []}


def test_a_city_given_by_name_fills_the_one_an_application_lacks(ready):
    applications.track(ready, TrackApplication(company="Acme", title="Dev"))
    applications.track(
        ready, TrackApplication(company="Acme", title="Dev", location="Milano", status="offer")
    )
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="Milan", notes="x"))
    assert _rows(ready) == [(None, "Milano", "offer")]


async def test_namesake_comuni_in_other_provinces_are_other_cities(ready):
    applications.track(ready, TrackApplication(company="Acme", title="Dev", location="Castro (BG)"))
    (job,) = await _stage(ready, [_job(1, title="Dev", location="Castro (LE)")])
    assert job.set_aside == [] and job.flags[0].code == "job.applied_same_role_elsewhere"


async def test_milan_and_milano_listings_are_duplicates(ready):
    _, second = await _stage(
        ready, [_job(1, title="Dev", location="Milan"), _job(2, title="Dev", location="Milano (MI)")]
    )
    assert second.set_aside != [] and second.set_aside[0].code == "job.duplicate"


async def test_a_location_that_names_no_place_is_not_shown_as_a_city(ready):
    applications.track(
        ready, TrackApplication(company="Acme", title="Dev", location="Remote", applied_at="2026-11-03")
    )
    (job,) = await _stage(ready, [_job(1, title="Dev", location="Milano")])
    assert [flag.render() for flag in job.flags] == ["You applied to the same role on 3 Nov"]


async def test_a_listing_that_moves_to_a_new_job_in_another_city_is_still_already_applied(ready):
    posting = {"source": "adzuna", "source_id": "A1", "url": "https://a.example/1", "title": "Dev"}
    first = save_job(ready, Adzuna.info, Job(**posting, company="Acme", location="Milano"))
    applications.track(ready, TrackApplication(job_id=first, applied_at="2026-11-03"))
    moved = save_job(ready, Adzuna.info, Job(**posting, company="Acme", location="Sesto San Giovanni (MI)"))
    assert moved != first
    (job,) = await _stage(ready, jobs.load_jobs(ready.conn, {moved}))
    assert job.set_aside[0].render() == "already applied on 3 Nov via Adzuna"


def test_the_migration_gives_job_linked_applications_their_listing_keys(ready, monkeypatch, tmp_path):
    import json
    import sqlite3

    from wwft import db

    every = db.migrations()
    conn = sqlite3.connect(tmp_path / "old.db")
    conn.row_factory = sqlite3.Row
    monkeypatch.setattr(db, "migrations", lambda: [m for m in every if m[0] != 203])
    db.migrate(conn)
    conn.execute(
        "INSERT INTO jobs (id, dedupe_key, title, company, remote, description, first_seen_at, last_seen_at) "
        "VALUES (1, 'k', 'Dev', 'Acme', 'onsite', 'd', 'x', 'x')"
    )
    conn.execute(
        "INSERT INTO job_sources (job_id, source, source_id, scope, url, raw, first_seen_at, last_seen_at) "
        "VALUES (1, 'adzuna', 'A1', 'it', 'https://x.example', '{}', 'x', 'x')"
    )
    conn.execute(
        "INSERT INTO applications (job_id, company, title, current_status) VALUES "
        "(1, 'Acme', 'Dev', 'applied'), (NULL, 'Acme', 'Dev', 'applied')"
    )
    conn.commit()
    monkeypatch.setattr(db, "migrations", lambda: every)
    db.migrate(conn)
    rows = conn.execute("SELECT listings FROM applications ORDER BY id").fetchall()
    assert [json.loads(r["listings"]) if r["listings"] else None for r in rows] == [[["adzuna", "A1"]], None]
    conn.close()


def _rejected(store, days_ago):
    """Job 1 (Acme, Dev, Milano) applied to and rejected days_ago; a later note leaves the rejection date."""
    from datetime import date, timedelta

    _job_with_listing(store, 1, "Milano")
    applications.track(store, TrackApplication(job_id=1, applied_at=date(2026, 1, 5)))
    applications.track(store, TrackApplication(job_id=1, status="rejected"))
    day = date.today() - timedelta(days=days_ago)
    store.conn.execute("UPDATE application_events SET date = ? WHERE status = 'rejected'", (day.isoformat(),))
    applications.track(store, TrackApplication(job_id=1, note="asked for feedback"))
    store.conn.commit()
    return jobs.short_day(day.isoformat())


async def test_a_rejection_sets_aside_the_same_cluster_within_the_cooldown_and_only_flags_another(ready):
    day = _rejected(ready, 10)
    same, other = await _stage(ready, [_job(1, title="Dev"), _job(2, title="Dev")])
    assert same.set_aside[0].code == f"job.{ReasonCode.ALREADY_REJECTED}"
    assert same.set_aside[0].render() == "already applied on 5 Jan via Adzuna, then rejected"
    assert other.set_aside == []
    assert [flag.render() for flag in other.flags] == [f"You were rejected for this role on {day}"]
    assert other.flags[0].code == f"job.{ReasonCode.REJECTED_BEFORE}"


async def test_after_the_cooldown_the_same_cluster_is_shown_as_rejected_before(ready):
    day = _rejected(ready, 180)
    (job,) = await _stage(ready, [_job(1, title="Dev")])
    assert job.set_aside == []
    assert [flag.render() for flag in job.flags] == [f"You were rejected for this role on {day}"]


async def test_the_cooldown_follows_the_reapply_setting(ready):
    _rejected(ready, 20)
    set_setting(ready, "applications.reapply_after_days", 21, "user")
    assert (await _stage(ready, [_job(1, title="Dev")]))[0].set_aside != []
    set_setting(ready, "applications.reapply_after_days", 20, "user")
    assert (await _stage(ready, [_job(1, title="Dev")]))[0].set_aside == []


def _quiet(store, days, **fields):
    from datetime import date, timedelta

    applied = date.today() - timedelta(days=days)
    return applications.track(store, TrackApplication(applied_at=applied, **fields))["id"]


def test_a_quiet_application_gets_a_no_response_proposal_that_confirms_and_undoes_as_new_events(ready):
    quiet = _quiet(ready, 30, company="Acme", title="Dev")
    _quiet(ready, 29, company="Beta", title="Dev")
    _quiet(ready, 90, company="Gamma", title="Dev", status="offer")
    (item,) = learning.list_learned(ready.conn, None, None)
    assert learning.list_learned(ready.conn, None, None) == [item]  # proposed once
    assert item["status"] == "proposed" and item["kind"] == "application_status"
    assert item["what"] == f'set application {quiet} ("Dev") from applied to no_response'
    assert applications.get_application(ready.conn, quiet)["current_status"] == "applied"
    report = learning.confirm_learning(ready, item["id"])
    assert report["status"] == "active" and report["undo"] == f"revert_learning {item['id']}"
    assert applications.get_application(ready.conn, quiet)["current_status"] == "no_response"
    (reverted,) = learning.revert_learning(ready, item["id"])
    assert reverted["status"] == "reverted"
    app = applications.get_application(ready.conn, quiet)
    assert app["current_status"] == "applied"
    assert [(e["status"], e["source"]) for e in app["history"]] == [
        ("applied", "user"),
        ("no_response", "learned"),
        ("applied", "undo"),
    ]
    assert [r["status"] for r in learning.list_learned(ready.conn, None, None)] == ["reverted"]


def test_a_no_response_proposal_follows_the_setting_and_goes_stale_when_the_status_changes(ready):
    quiet = _quiet(ready, 10, company="Acme", title="Dev")
    assert learning.list_learned(ready.conn, None, None) == []
    set_setting(ready, "applications.no_response_days", 10, "user")
    (item,) = learning.list_learned(ready.conn, None, None)
    applications.track(ready, TrackApplication(company="Acme", title="Dev", status="interviewing"))
    with pytest.raises(SettingError, match=f"application {quiet} has changed since"):
        learning.confirm_learning(ready, item["id"])
    assert applications.get_application(ready.conn, quiet)["current_status"] == "interviewing"


def test_a_newer_no_response_item_for_the_same_application_retires_the_older_one(ready):
    from datetime import date, timedelta

    quiet = _quiet(ready, 40, company="Acme", title="Dev")
    (first,) = learning.list_learned(ready.conn, None, None)
    learning.confirm_learning(ready, first["id"])
    learning.revert_learning(ready, first["id"])
    old = (date.today() - timedelta(days=40)).isoformat()
    ready.conn.execute("UPDATE application_events SET date = ? WHERE application_id = ?", (old, quiet))
    ready.conn.commit()
    second = learning.list_learned(ready.conn, None, None)[-1]
    learning.confirm_learning(ready, second["id"])
    assert [r["status"] for r in learning.list_learned(ready.conn, None, None)] == ["reverted", "active"]
    assert [r["id"] for r in learning.revert_learning(ready, "all")] == [second["id"]]


def _age(store, application_id, days):
    from datetime import date, timedelta

    day = (date.today() - timedelta(days=days)).isoformat()
    store.conn.execute(
        "UPDATE application_events SET date = ? WHERE application_id = ?", (day, application_id)
    )
    store.conn.commit()


async def test_a_status_other_than_applied_given_at_create_is_dated_today(ready):
    from datetime import date

    _job_with_listing(ready, 1, "Milano")
    applications.track(ready, TrackApplication(job_id=1, applied_at=date(2026, 1, 5), status="rejected"))
    (job,) = await _stage(ready, [_job(1, title="Dev")])
    assert job.set_aside[0].code == f"job.{ReasonCode.ALREADY_REJECTED}"
    _quiet(ready, 90, company="Beta", title="Ops", status="interviewing")
    assert learning.list_learned(ready.conn, None, None) == []
    table = "| Company | Role | Date | Status |\n|---|---|---|---|\n| Gamma | Dev | 2026-01-05 | rejected |\n"
    history.import_history(ready, table)
    (imported,) = [a for a in applications.load_applications(ready.conn) if a["company"] == "Gamma"]
    assert imported["applied_at"] == "2026-01-05" and imported["status_since"] == date.today().isoformat()


@pytest.mark.parametrize("status", ["screening", "interviewing"])
def test_a_quiet_application_in_screening_or_interviewing_gets_a_proposal_and_undo_restores_it(ready, status):
    app_id = _quiet(ready, 0, company="Acme", title="Dev", status=status)
    _age(ready, app_id, 30)
    (item,) = learning.list_learned(ready.conn, None, None)
    assert item["what"] == f'set application {app_id} ("Dev") from {status} to no_response'
    learning.confirm_learning(ready, item["id"])
    learning.revert_learning(ready, item["id"])
    assert applications.get_application(ready.conn, app_id)["current_status"] == status


def test_a_recent_note_on_an_old_application_blocks_the_proposal(ready):
    app_id = _quiet(ready, 60, company="Acme", title="Dev")
    applications.track(ready, TrackApplication(company="Acme", title="Dev", note="sent a follow-up"))
    assert applications.get_application(ready.conn, app_id)["history"][-1]["note"] == "sent a follow-up"
    assert learning.list_learned(ready.conn, None, None) == []


def test_a_note_after_the_proposal_makes_it_stale_and_the_next_proposal_replaces_it(ready):
    app_id = _quiet(ready, 30, company="Acme", title="Dev")
    (old,) = learning.list_learned(ready.conn, None, None)
    applications.track(ready, TrackApplication(company="Acme", title="Dev", note="still waiting"))
    with pytest.raises(SettingError, match=f"application {app_id} has changed since"):
        learning.confirm_learning(ready, old["id"])
    _age(ready, app_id, 31)  # the note's day, now a month old
    (new,) = learning.list_learned(ready.conn, None, None)
    assert new["evidence"]["last_update"] != old["evidence"]["last_update"] and new["status"] == "proposed"
    assert learning.confirm_learning(ready, new["id"])["status"] == "active"
