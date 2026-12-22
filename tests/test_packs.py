import re
from datetime import date
from importlib.metadata import EntryPoint, entry_points
from importlib.resources import files

import pytest
from support.market_pack import register_packs

import wwft.packs as packs
from wwft.packs import (
    ContractWords,
    LanguageWords,
    PackError,
    ProfileWords,
    installed_packs,
    load_pack,
    markets_for,
    pack_place_name,
    place_names,
    union_words,
    wanted_locations,
)

PLUGIN = {
    "id": "it",
    "version": 1,
    "name": "Italy extras",
    "country": "IT",
    "locales": ["it", "de"],
    "work_mode_phrases": {"remote": ["vollständig remote"], "hybrid": ["ibrido"]},
    "companies": [{"name": "Prima again", "ats": "lever", "slug": "prima"}],
    "region_names": {"de": ["Tyskland"], "europe": ["Europa"]},
    "municipalities": [{"name": "Nuova Rho", "province": "MI", "lat": 45.5, "lon": 9.0}],
    "provinces": {"MI": {"name": "Not Milano", "capitals": ["Nuova Rho"]}},
    "areas": [{"name": "Lomellina", "provinces": ["PV"]}],
    "area_phrases": {"around": ["dintorni di {place}"]},
    "title_gender_forms": ["/trice"],
    "generic_titles": ["Barista"],
    "role_families": [
        {
            "id": "backend",
            "name": "x",
            "description": "x",
            "synonyms": {"it": ["sviluppatore backend", "backendista"]},
        },
        {
            "id": "gamedev",
            "name": "Game development",
            "description": "Games.",
            "synonyms": {"en": ["game developer"]},
        },
    ],
}


def plugin_pack():
    return PLUGIN


def test_the_italy_pack():
    pack = load_pack("it")
    assert pack.country == "IT"
    assert len(pack.role_families) >= 13
    assert "backend" in [family.id for family in pack.role_families]
    assert pack.salary and (pack.salary.currency, pack.salary.term) == ("EUR", "RAL")
    assert {"S.p.A.", "S.r.l.", "Srl", "S.a.s.", "S.n.c.", "S.c.a.r.l."} <= set(pack.legal_suffixes)
    assert "azienda cliente" in pack.agency_phrases and "per conto di" not in pack.agency_phrases
    assert "Adecco" in pack.agency_names
    assert "smart working" in pack.work_mode_phrases.partial_remote
    regions = [place for place in pack.places if place.region is None]
    capitals = [place for place in pack.places if place.region is not None]
    assert (len(regions), len(capitals)) == (20, 109)
    boards = {(c.name, c.ats, c.region) for c in pack.companies}
    assert ("Prima Assicurazioni", "lever", "eu") in boards and ("Musixmatch", "lever", "global") in boards
    assert "Trustfull" not in {c.name for c in pack.companies}


@pytest.mark.parametrize(
    ("locations", "markets"),
    [
        (["Milan"], {"it": ["Milan"]}),
        (["Bolzano/Bozen, Südtirol"], {"it": ["Bolzano/Bozen, Südtirol"]}),
        (["Lombardia", "Berlin"], {"it": ["Lombardia"]}),
        (["Berlin"], {}),
        (["Italia"], {"it": ["Italia"]}),
        (["Milano (MI), Italia"], {"it": ["Milano (MI), Italia"]}),
        (["Milano - Lombardia"], {"it": ["Milano - Lombardia"]}),
        # Accents, curly apostrophes and the English or short forms people write.
        (
            ["Reggio Emilia", "Forli", "L’Aquila", "Alto Adige", "Sicily", "Tuscany"],
            {"it": ["Reggio Emilia", "Forli", "L’Aquila", "Alto Adige", "Sicily", "Tuscany"]},
        ),
        # A place word inside another country's location is not that place.
        (["Venice, CA", "Naples, FL", "Como, Spain", "Remote (America Latina)", "Latina Ave"], {}),
    ],
)
def test_markets_from_locations(locations, markets):
    assert markets_for(locations, [load_pack("it")]) == markets


def test_english_names_reach_the_italian_ones():
    assert place_names("Leghorn", [load_pack("it")]) == {"leghorn", "livorno"}
    assert pack_place_name("Milan", [load_pack("it")]) == ["Milano"]
    assert pack_place_name("Somewhere", [load_pack("it")]) == ["Somewhere"]
    assert place_names("Somewhere", [load_pack("it")]) == {"somewhere"}


def test_a_location_resolves_only_when_every_part_is_a_place():
    it = [load_pack("it")]
    assert place_names("Venice, CA", it) == {"venice, ca"}
    assert pack_place_name("Milano, Texas", it) == ["Milano, Texas"]
    assert pack_place_name("Torino/Milano", it) == ["Torino", "Milano"]
    assert pack_place_name("Milano (MI), ITALIA", it) == ["Milano"]
    assert {"bergamo", "milano", "lombardia"} <= place_names("Lombardy", it)
    assert "milan" in place_names("Milano, Italia", it) and "bergamo" not in place_names("Milan", it)


def test_wanted_locations_drop_blanks_and_a_country_means_the_whole_market():
    it = [load_pack("it")]
    assert wanted_locations(["Milano", " ", "Roma"], it) == ["Milano", "Roma"]
    assert wanted_locations(["ITALIA", "Milano"], it) == []


def test_installed_packs():
    assert [pack.id for pack in installed_packs()] == ["it"]


def test_plugins_extend_a_pack_without_removing_anything(monkeypatch):
    register_packs(monkeypatch, EntryPoint("it", "test_packs:plugin_pack", packs.GROUP))
    pack = load_pack("it")
    backend = next(f for f in pack.role_families if f.id == "backend")
    assert backend.name == "Backend"
    assert backend.synonyms["it"].count("sviluppatore backend") == 1
    assert "backendista" in backend.synonyms["it"]
    assert pack.role_families[-1].id == "gamedev"
    assert pack.locales == ["en", "it", "de"]
    assert pack.legal_suffixes[0] == "S.p.A." and pack.places
    assert pack.work_mode_phrases.remote[-1] == "vollständig remote"
    assert pack.work_mode_phrases.hybrid.count("ibrido") == 1
    assert [c.name for c in pack.companies if c.slug == "prima"] == ["Prima Assicurazioni"]
    assert pack.region_names == {"de": ["Tyskland"], "europe": ["Europa"]}
    assert pack.provinces["MI"].name == "Milano" and pack.municipalities[-1].name == "Nuova Rho"
    assert [area.name for area in pack.areas][-1] == "Lomellina"
    assert pack.area_phrases.around == ["zona {place}", "dintorni di {place}"]
    assert pack.title_gender_forms[-1] == "/trice"
    assert pack.generic_titles[0] == "Impiegato/a amministrativo/a" and pack.generic_titles[-1] == "Barista"
    merged = packs._merge(pack, pack.model_copy(update={"region_names": {"de": ["Saksa", "Tyskland"]}}))
    assert merged.region_names == {"de": ["Tyskland", "Saksa"], "europe": ["Europa"]}


def test_plugins_add_extraction_words():
    pack = packs.load_pack("it")
    extra = pack.model_copy(
        update={
            "branch_words": ["sede", "succursale"],
            "language_words": LanguageWords(names={"en": ["inglese", "anglosassone"]}),
            "profile_words": ProfileWords(years=["anni", "annualità"]),
            "contract_words": ContractWords(on_call=["lavoro a chiamata", "job on call"]),
            "implied_languages": ["it", "en"],
            "evergreen_phrases": ["autocandidatura", "candidatura libera"],
            "evergreen_title_phrases": ["talent pool", "vivaio talenti"],
            "own_hiring_phrases": ["unisciti a noi"],
            "home_words": ["dal divano"],
            "office_words": ["in negozio"],
            "renewal_words": ["proroga"],
        }
    )
    merged = packs._merge(pack, extra)
    assert merged.requirement_words == pack.requirement_words and merged.resume_words == pack.resume_words
    assert merged.branch_words == ["filiale", "divisione", "sede", "succursale"]
    assert merged.language_words.names["en"] == ["inglese", "anglosassone"]
    assert merged.language_words.levels == pack.language_words.levels
    assert merged.implied_languages == ["it", "en"]
    assert merged.profile_words.years == ["anni", "anno", "annualità"]
    assert merged.contract_words.on_call[-2:] == ["contratto intermittente", "job on call"]
    assert merged.evergreen_phrases == [*pack.evergreen_phrases, "candidatura libera"]
    assert merged.evergreen_title_phrases == [*pack.evergreen_title_phrases, "vivaio talenti"]
    assert merged.own_hiring_phrases == [*pack.own_hiring_phrases, "unisciti a noi"]
    assert merged.home_words == [*pack.home_words, "dal divano"]
    assert merged.office_words == [*pack.office_words, "in negozio"]
    assert merged.renewal_words == [*pack.renewal_words, "proroga"]


def test_word_models_join_every_pack():
    joined = union_words(
        ProfileWords(years=["anni"]), ProfileWords(years=["anno"]), ProfileWords(years=["ans"])
    )
    assert joined.years == ["anni", "anno", "ans"]


def test_union_keeps_order_and_adds_only_unequal_items():
    rho, milano, como = (
        packs.Municipality(name=name, province=code, lat=45.5, lon=9.0)
        for name, code in (("Rho", "MI"), ("Milano", "MI"), ("Como", "CO"))
    )
    other_rho = rho.model_copy(update={"province": "XX"})
    merged = packs._union([rho, milano], [como, milano.model_copy(), other_rho, rho.model_copy()])
    assert merged == [rho, milano, como, other_rho]
    assert packs._union(["b", "a"], ["c", "a", "b", "d"]) == ["b", "a", "c", "d"]


def unknown_language_pack():
    return PLUGIN | {"language_words": {"names": {"sv": ["svedese"]}}}


def test_a_pack_names_only_languages_core_knows(monkeypatch):
    register_packs(monkeypatch, EntryPoint("it", "test_packs:unknown_language_pack", packs.GROUP))
    with pytest.raises(PackError, match="language_words names a language wwft does not know: sv"):
        load_pack("it")


def broken_pack():
    return PLUGIN | {
        "role_families": [{"id": "empty", "name": "x", "description": "x", "synonyms": {"en": []}}]
    }


def capitalless_pack():
    return PLUGIN | {"provinces": {"XX": {"name": "Nowhere", "capitals": ["Atlantide"]}}}


def test_a_province_capital_must_be_one_of_the_packs_municipalities(monkeypatch):
    register_packs(monkeypatch, EntryPoint("it", "test_packs:capitalless_pack", packs.GROUP))
    with pytest.raises(PackError, match="capital is not among the municipalities: XX"):
        load_pack("it")


def test_a_broken_plugin_pack_is_a_pack_error(monkeypatch):
    register_packs(monkeypatch, EntryPoint("it", "test_packs:broken_pack", packs.GROUP))
    with pytest.raises(PackError, match="role family empty has no synonyms"):
        load_pack("it")


def unknown_place_pack():
    return PLUGIN | {"region_names": {"narnia": ["Narnia"]}}


def test_a_pack_names_only_places_core_knows(monkeypatch):
    register_packs(monkeypatch, EntryPoint("it", "test_packs:unknown_place_pack", packs.GROUP))
    with pytest.raises(PackError, match="region_names names no country or region wwft knows: narnia"):
        load_pack("it")


def unknown_implied_pack():
    return PLUGIN | {"implied_languages": ["sv"]}


def test_a_pack_implies_only_languages_core_knows(monkeypatch):
    register_packs(monkeypatch, EntryPoint("it", "test_packs:unknown_implied_pack", packs.GROUP))
    with pytest.raises(PackError, match="implied_languages names a language wwft does not know: sv"):
        load_pack("it")


def test_a_plugin_must_return_the_pack_it_registers(monkeypatch):
    register_packs(
        monkeypatch,
        EntryPoint("de", "wwft_market_it:pack", packs.GROUP),
    )
    with pytest.raises(PackError, match="returns pack 'it'"):
        load_pack("de")


@pytest.mark.parametrize(
    ("api", "why"),
    [
        (">=2.0,<3", "needs market API >=2.0,<3, wwft has 1.1; update wwft"),
        ("~=1.5", "needs market API ~=1.5, wwft has 1.1; update wwft"),
        ("<1.0", "needs market API <1.0, wwft has 1.1; update the pack"),
        ("==0.*", "needs market API ==0.*, wwft has 1.1; update the pack"),
        (None, "declares no valid market API range; update the pack"),
        ("one", "declares no valid market API range; update the pack"),
    ],
)
def test_a_pack_outside_the_market_api_is_off_and_never_imported(monkeypatch, api, why):
    register_packs(monkeypatch, EntryPoint("zz", "no_such_module:pack", packs.GROUP), api=api)
    with pytest.raises(PackError, match=f"^market pack no_such_module {re.escape(why)}$"):
        load_pack("zz")
    assert [pack.id for pack in installed_packs()] == ["it"]


def test_a_plugin_outside_the_market_api_turns_its_whole_pack_off(monkeypatch):
    register_packs(monkeypatch, EntryPoint("it", "test_packs:plugin_pack", packs.GROUP), api=">=2")
    with pytest.raises(PackError, match="update wwft"):
        load_pack("it")
    assert installed_packs() == []


def test_with_no_pack_installed_wwft_names_the_one_to_add(monkeypatch):
    monkeypatch.setattr(packs, "distributions", list)
    assert installed_packs() == []
    with pytest.raises(PackError, match="^no market installed: wwft market add it$"):
        load_pack("it")


def test_missing_pack():
    with pytest.raises(PackError, match="no market pack 'zz'"):
        load_pack("zz")


def shared_name_pack():
    return PLUGIN | {"region_names": {"eu": ["Europa"]}}


def test_a_pack_name_that_two_places_share_is_a_pack_error(monkeypatch):
    register_packs(monkeypatch, EntryPoint("it", "test_packs:shared_name_pack", packs.GROUP))
    with pytest.raises(PackError, match="'Europa' names both"):
        packs.load_packs(["it"])


def first_pack():
    return PLUGIN | {"region_names": {"eu": ["Zzland"]}}


def second_pack():
    return PLUGIN | {"id": "de", "country": "DE", "region_names": {"europe": ["Zzland"]}}


def second_pack_same_key():
    return second_pack() | {"region_names": {"eu": ["Zzland"]}}


def test_two_packs_may_not_name_different_places_alike(monkeypatch):
    register_packs(
        monkeypatch,
        EntryPoint("it", "test_packs:first_pack", packs.GROUP),
        EntryPoint("de", "test_packs:second_pack", packs.GROUP),
    )
    with pytest.raises(PackError, match="'Zzland' names both"):
        packs.load_packs(["it", "de"])


def test_two_packs_may_name_the_same_place_alike(monkeypatch):
    register_packs(
        monkeypatch,
        EntryPoint("it", "test_packs:first_pack", packs.GROUP),
        EntryPoint("de", "test_packs:second_pack_same_key", packs.GROUP),
    )
    assert [pack.id for pack in packs.load_packs(["it", "de"])] == ["it", "de"]


def test_every_pack_resolves_a_location_by_its_own_countries(monkeypatch):
    other = {
        "id": "xx", "version": 1, "name": "X", "country": "XX", "locales": ["xx"], "country_names": ["Xland"],
        "role_families": [{"id": "a", "name": "A", "description": "a", "synonyms": {"xx": ["a"]}}],
        "places": [{"name": "Xtown"}],
    }  # fmt: skip
    monkeypatch.setitem(globals(), "other_pack", lambda: other)
    register_packs(monkeypatch, EntryPoint("xx", "test_packs:other_pack", packs.GROUP))
    both = [load_pack("it"), load_pack("xx")]
    assert markets_for(["Xtown, Xland", "Milano, Italia", "Xland"], both) == {
        "it": ["Milano, Italia"],
        "xx": ["Xtown, Xland", "Xland"],
    }
    assert pack_place_name("Xtown, Xland", both) == ["Xtown"]
    assert wanted_locations(["Xtown", "Xland"], both) == []


def exclusion_problems(readme: str) -> list[str]:
    section = re.search(r"^## Excluded sources\n(.*?)(?=^## |\Z)", readme, re.MULTILINE | re.DOTALL)
    rows = [line for line in section.group(1).splitlines() if line.startswith("|")][2:] if section else []
    if not rows:
        return ["no Excluded sources table"]
    problems = []
    for row in rows:
        source, reason, checked = (cell.strip() for cell in row.strip("|").split("|"))
        if not reason:
            problems.append(f"{source}: no reason")
        try:
            date.fromisoformat(checked)
        except ValueError:
            problems.append(f"{source}: no ISO check date")
    return problems


@pytest.mark.parametrize("entry", entry_points(group=packs.GROUP), ids=lambda entry: entry.name)
def test_every_market_pack_documents_its_excluded_sources(entry):
    readme = files(entry.module).joinpath("README.md").read_text(encoding="utf-8")
    assert exclusion_problems(readme) == []


EXCLUSIONS = "## Excluded sources\n\n| Source | Reason | Checked |\n| - | - | - |\n"


@pytest.mark.parametrize(
    ("readme", "problem"),
    [
        ("# Pack\n\n## Sources\n\n- Jooble\n", "no Excluded sources table"),
        ("## Excluded sources\n\nNone yet.\n", "no Excluded sources table"),
        (EXCLUSIONS + "| X |  | 2026-12-17 |\n", "X: no reason"),
        (EXCLUSIONS + "| X | Closed |  |\n", "X: no ISO check date"),
    ],
)
def test_the_exclusions_check_fails_without_a_table_reason_or_date(readme, problem):
    assert exclusion_problems(readme) == [problem]
