"""respx routes serving the synthetic source fixtures; tests never reach a real job board."""

import json
from pathlib import Path

import httpx
import respx

FIXTURES = Path(__file__).parent.parent / "fixtures" / "sources"


def fixture(name: str) -> object:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def mock_sources(mock: respx.MockRouter) -> dict[str, respx.Route]:
    def arbeitnow(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=fixture(f"arbeitnow_page{request.url.params['page']}.json"))

    return {
        "adzuna": mock.get("https://api.adzuna.com/v1/api/jobs/it/search/1").respond(
            json=fixture("adzuna_it.json")
        ),
        "jooble": mock.post("https://it.jooble.org/api/test-key").respond(json=fixture("jooble_it.json")),
        "remotive": mock.get("https://remotive.com/api/remote-jobs").respond(json=fixture("remotive.json")),
        "arbeitnow": mock.get("https://www.arbeitnow.com/api/job-board-api").mock(side_effect=arbeitnow),
        "lever_prima_global": mock.get("https://api.lever.co/v0/postings/prima").respond(404),
        "lever_prima_eu": mock.get("https://api.eu.lever.co/v0/postings/prima").respond(
            json=fixture("lever_prima.json")
        ),
        "lever_musixmatch": mock.get("https://api.lever.co/v0/postings/musixmatch").respond(json=[]),
        "lever_elty": mock.get("https://api.lever.co/v0/postings/elty").respond(json=[]),
        "greenhouse_shopfully": mock.get("https://boards-api.greenhouse.io/v1/boards/shopfully/jobs").respond(
            json={"jobs": []}
        ),
        "workable_moneyfarm": mock.get("https://apply.workable.com/api/v1/widget/accounts/moneyfarm").respond(
            json={"name": "Moneyfarm", "jobs": []}
        ),
        "workable": mock.get(
            url__regex=r"https://apply\.workable\.com/api/v1/widget/accounts/[\w-]+"
        ).respond(json={"name": "Board", "jobs": []}),
    }
