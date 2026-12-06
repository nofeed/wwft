"""`wwft pack build`: fetch ESCO occupation labels for a pack's ISCO codes, on the user's machine.

The repo ships no ESCO data, only our own family names and the ISCO-08 codes each family covers. The
build walks ESCO's public API from those codes down to occupations and stores their labels locally;
load_pack then adds them to the family synonyms. ESCO © European Union.
"""

import asyncio
import json
from typing import Any

import httpx

from wwft import __version__
from wwft.db import now
from wwft.packs import MarketPack, esco_build_path

API = "https://ec.europa.eu/esco/api"
ISCO = "http://data.europa.eu/esco/isco/C"
CONCURRENCY = 6
TIMEOUT_SECONDS = 30
MIN_LABEL_CHARS = 3

ESCO_ERRORS = (httpx.HTTPError, KeyError, ValueError)


class EscoBuild:
    def __init__(self, pack: MarketPack, client: httpx.AsyncClient) -> None:
        self.pack = pack
        self.client = client
        self.limit = asyncio.Semaphore(CONCURRENCY)
        self.family_by_code = {code: f.id for f in pack.role_families for code in f.isco}

    async def _get(self, kind: str, uri: str) -> dict[str, Any]:
        async with self.limit:
            response = await self.client.get(f"{API}/resource/{kind}", params={"uri": uri, "language": "en"})
        response.raise_for_status()
        result: dict[str, Any] = response.json()
        return result

    async def _occupation(self, uri: str) -> dict[str, Any] | None:
        """One occupation, or None when ESCO's server fails on that record (it does, for a few)."""
        try:
            return await self._get("occupation", uri)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < httpx.codes.INTERNAL_SERVER_ERROR:
                raise
            return None

    async def _occupation_uris(self, concept_uri: str) -> set[str]:
        concept = await self._get("concept", concept_uri)
        links = concept["_links"]
        found = {link["uri"] for link in links.get("narrowerOccupation", [])}
        below = await asyncio.gather(
            *(self._occupation_uris(link["uri"]) for link in links.get("narrowerConcept", []))
        )
        return found.union(*below)

    def _family_for(self, code: str) -> str | None:
        """The family whose ISCO code is the longest prefix of the occupation's code."""
        matches = [c for c in self.family_by_code if code.startswith(c)]
        return self.family_by_code[max(matches, key=len)] if matches else None

    def _labels(self, occupation: dict[str, Any], locale: str) -> list[str]:
        preferred = (occupation.get("preferredLabel") or {}).get(locale, "")
        alternatives = (occupation.get("alternativeLabel") or {}).get(locale, [])
        labels = [part.strip() for part in preferred.split("/")] + [label.strip() for label in alternatives]
        return [label for label in labels if len(label) >= MIN_LABEL_CHARS]

    async def run(self) -> dict[str, Any]:
        roots = sorted({code for family in self.pack.role_families for code in family.isco})
        uris = set().union(*await asyncio.gather(*(self._occupation_uris(ISCO + code) for code in roots)))
        fetched = await asyncio.gather(*(self._occupation(uri) for uri in sorted(uris)))
        occupations = [occupation for occupation in fetched if occupation is not None]
        families: dict[str, dict[str, list[str]]] = {}
        for occupation in occupations:
            family_id = self._family_for(occupation.get("code", ""))
            if family_id is None:
                continue
            for locale in self.pack.locales:
                labels = families.setdefault(family_id, {}).setdefault(locale, [])
                labels.extend(label for label in self._labels(occupation, locale) if label not in labels)
        root = (await self.client.get(f"{API}/")).json()
        return {
            "pack": self.pack.id,
            "source": "ESCO, © European Union",
            "api_version": root.get("version"),
            "fetched_at": now(),
            "occupations": len(occupations),
            "skipped": len(fetched) - len(occupations),
            "families": families,
        }


async def build_pack(pack: MarketPack) -> dict[str, Any]:
    headers = {"User-Agent": f"wwft/{__version__} (pack build)"}
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, headers=headers) as client:
        built = await EscoBuild(pack, client).run()
    path = esco_build_path(pack.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(built, ensure_ascii=False), encoding="utf-8")
    return built
