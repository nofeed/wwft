import asyncio
import json

import httpx
import pytest
import respx
from conftest import resume_text

from wwft import cli, esco
from wwft.extract import extract_claims
from wwft.onboarding import status
from wwft.packs import esco_build_path, family_hits, groups_of, load_pack, with_subfamilies

ISCO = "http://data.europa.eu/esco/isco/C"
OCCUPATION = "http://data.europa.eu/esco/occupation/"


def _families(name):
    claims = extract_claims(resume_text(name), load_pack("it").role_families)
    return next(claim.value for claim in claims if claim.field == "role_families")


@pytest.mark.parametrize(
    ("resume", "expected"),
    [
        ("sales_it", {"sales"}),
        ("warehouse_it", {"logistics", "drivers_transport"}),
        ("nurse_en", {"healthcare"}),
        ("python", {"backend"}),
    ],
)
def test_role_families_from_tech_and_non_tech_resumes(resume, expected):
    assert set(_families(resume)) >= expected


def test_the_pack_covers_any_job_seeker_with_tech_as_one_group():
    pack = load_pack("it")
    families = {f.id: f for f in pack.role_families}
    assert pack.version == 6
    assert {
        "sales",
        "admin",
        "logistics",
        "healthcare",
        "drivers_transport",
        "operations_manufacturing",
    } <= set(families)
    assert families["backend"].group == "it" and families["sales"].group is None
    codes = [code for family in pack.role_families for code in family.isco]
    assert len(codes) == len(set(codes))


def test_choosing_a_group_includes_its_subfamilies():
    families = load_pack("it").role_families
    assert {"backend", "frontend", "it"} <= with_subfamilies(["it"], families)
    assert groups_of({"backend", "sales"}, families) == {"it"}


def _concept(code, narrower=(), occupations=()):
    return {
        "_links": {
            "narrowerConcept": [{"uri": f"{ISCO}{c}"} for c in narrower],
            "narrowerOccupation": [{"uri": f"{OCCUPATION}{o}"} for o in occupations],
        }
    }


def _occupation(code, it, en, alt_it=()):
    return {"code": code, "preferredLabel": {"it": it, "en": en}, "alternativeLabel": {"it": list(alt_it)}}


def _mock_esco(mock, api):
    concepts = {
        "C83": _concept("83", narrower=["832"]),
        "C832": _concept("832", occupations=["van"]),
        "C25": _concept("25", narrower=["2512"]),
        "C2512": _concept("2512", occupations=["dev"]),
    }
    occupations = {
        "van": _occupation("8322.1", "autista di furgone/autista di furgoni", "van driver", ["furgonista"]),
        "dev": _occupation("2512.4", "sviluppatore di software", "software developer"),
        "broken": None,
    }

    def concept(request):
        code = request.url.params["uri"].rsplit("/", 1)[1]
        return httpx.Response(200, json=concepts.get(code, _concept(code)))

    def occupation(request):
        key = request.url.params["uri"].rsplit("/", 1)[1]
        return httpx.Response(200, json=occupations[key]) if occupations.get(key) else httpx.Response(500)

    mock.get(f"{api}/resource/concept").mock(side_effect=concept)
    mock.get(f"{api}/resource/occupation").mock(side_effect=occupation)
    mock.get(f"{api}/").respond(json={"version": "1.1.3"})


@respx.mock
def test_pack_build_adds_esco_labels_locally(offline_esco):
    _mock_esco(respx.mock, offline_esco)
    built = asyncio.run(esco.build_pack(load_pack("it")))
    assert built["api_version"] == "1.1.3" and built["occupations"] == 2
    assert built["families"]["drivers_transport"]["it"] == [
        "autista di furgone",
        "autista di furgoni",
        "furgonista",
    ]
    assert built["families"]["it"]["en"] == ["software developer"]
    assert json.loads(esco_build_path("it").read_text())["fetched_at"] == built["fetched_at"]
    drivers = next(f for f in load_pack("it").role_families if f.id == "drivers_transport")
    assert "furgonista" in drivers.synonyms["it"]
    assert family_hits("Cercasi furgonista", load_pack("it").role_families)[0][1] == "drivers_transport"


@respx.mock
def test_one_broken_esco_record_is_skipped(offline_esco):
    _mock_esco(respx.mock, offline_esco)
    respx.get(f"{offline_esco}/resource/concept").mock(
        side_effect=lambda request: httpx.Response(200, json=_concept("x", occupations=["van", "broken"]))
    )
    built = asyncio.run(esco.build_pack(load_pack("it")))
    assert (built["occupations"], built["skipped"]) == (1, 1)


def test_setup_goes_on_when_esco_is_down(in_italy, capsys):
    cli.build_packs(in_italy)
    assert "ESCO is not reachable (ConnectError)" in capsys.readouterr().out
    assert status(in_italy)["esco_packs"] == {"it": "missing: run `wwft pack build`"}
