"""Regenerate src/wwft/packs/it_municipalities.json.gz from ISTAT open data (standard library only).

Sources, both ISTAT, licensed CC BY 4.0 (https://www.istat.it/note-legali/):
- Elenco dei comuni italiani: names, province, province code (sigla), provincial capitals. The xlsx is
  the current list (the csv at the same address was last updated in January 2024).
  https://www.istat.it/storage/codici-unita-amministrative/Elenco-comuni-italiani.xlsx
- Confini delle unità amministrative a fini statistici, generalised, 1 January 2026 (WGS84 UTM 32N).
  https://www.istat.it/storage/cartografia/confini_amministrativi/generalizzati/2026/Limiti01012026_g.zip

Changes by wwft: coordinates are the centroid of each comune's boundary polygon, converted to WGS84
latitude and longitude and rounded to 4 decimals; columns not listed above are dropped.

Usage: uv run python scripts/build_it_municipalities.py [elenco.xlsx limiti.zip]
With no arguments both files are downloaded.
"""

import gzip
import io
import json
import math
import struct
import sys
import urllib.request
import zipfile
from datetime import date
from pathlib import Path
from xml.etree import ElementTree

ELENCO_URL = "https://www.istat.it/storage/codici-unita-amministrative/Elenco-comuni-italiani.xlsx"
LIMITI_URL = (
    "https://www.istat.it/storage/cartografia/confini_amministrativi/generalizzati/2026/Limiti01012026_g.zip"
)
SHAPES = "Com01012026_g/Com01012026_g_WGS84"
OUT = Path(__file__).resolve().parents[1] / "src" / "wwft" / "packs" / "it_municipalities.json.gz"

SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
COLUMNS = {
    "code": "Codice Comune formato alfanumerico",
    "name": "Denominazione in italiano",
    "other": "Denominazione altra lingua",
    "province": "Denominazione dell'Unità territoriale sovracomunale \n(valida a fini statistici)",
    "capital": "Flag Comune capoluogo di Provincia/Città metropolitana/libero consorzio",
    "sigla": "Sigla automobilistica",
}
# Comuni created after the boundaries' date, and the comuni they merged (ISTAT, variazioni amministrative).
MERGED = {"024129": ("024027", "024071")}  # Castegnero Nanto: Castegnero, Nanto (VI)

# Provinces ISTAT flags several capitals for: the one wwft places the province at (its seat).
SEATS = {
    "FC": "Forlì", "PU": "Pesaro", "MS": "Massa", "BT": "Andria", "OT": "Olbia", "OG": "Tortolì",
    "VS": "Sanluri", "CI": "Carbonia",
}  # fmt: skip

# ISTAT projects the whole country in UTM zone 32N on WGS84.
A, F, K0, LON0 = 6378137.0, 1 / 298.257223563, 0.9996, math.radians(9.0)


def utm32_to_latlon(easting: float, northing: float) -> tuple[float, float]:
    """Inverse transverse Mercator (Snyder, USGS Professional Paper 1395, p. 63)."""
    e2 = F * (2 - F)
    ep2 = e2 / (1 - e2)
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    mu = northing / K0 / (A * (1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256))
    phi = (
        mu
        + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu)
        + (21 * e1**2 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu)
        + (151 * e1**3 / 96) * math.sin(6 * mu)
        + (1097 * e1**4 / 512) * math.sin(8 * mu)
    )
    c = ep2 * math.cos(phi) ** 2
    t = math.tan(phi) ** 2
    n = A / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    r = A * (1 - e2) / (1 - e2 * math.sin(phi) ** 2) ** 1.5
    d = (easting - 500000.0) / (n * K0)
    lat = phi - (n * math.tan(phi) / r) * (
        d**2 / 2
        - (5 + 3 * t + 10 * c - 4 * c**2 - 9 * ep2) * d**4 / 24
        + (61 + 90 * t + 298 * c + 45 * t**2 - 252 * ep2 - 3 * c**2) * d**6 / 720
    )
    lon = LON0 + (
        d - (1 + 2 * t + c) * d**3 / 6 + (5 - 2 * c + 28 * t - 3 * c**2 + 8 * ep2 + 24 * t**2) * d**5 / 120
    ) / math.cos(phi)
    return math.degrees(lat), math.degrees(lon)


def centroid(rings: list[list[tuple[float, float]]]) -> tuple[float, float]:
    """Area centroid of a polygon's rings; holes wind the other way and subtract."""
    area = cx = cy = 0.0
    for ring in rings:
        for (x0, y0), (x1, y1) in zip(ring, ring[1:], strict=False):
            cross = x0 * y1 - x1 * y0
            area += cross
            cx += (x0 + x1) * cross
            cy += (y0 + y1) * cross
    return cx / (3 * area), cy / (3 * area)


def polygons(shp: bytes) -> list[list[list[tuple[float, float]]]]:
    shapes, offset = [], 100
    while offset < len(shp):
        _, words = struct.unpack(">ii", shp[offset : offset + 8])
        body = shp[offset + 8 : offset + 8 + 2 * words]
        offset += 8 + 2 * words
        kind, parts_count, points_count = struct.unpack("<i32xii", body[:44])
        if kind != 5:
            raise ValueError(f"expected polygons, found shape type {kind}")
        parts = [*struct.unpack(f"<{parts_count}i", body[44 : 44 + 4 * parts_count]), points_count]
        flat = struct.unpack(f"<{2 * points_count}d", body[44 + 4 * parts_count :])
        points = list(zip(flat[::2], flat[1::2], strict=True))
        shapes.append([points[start:end] for start, end in zip(parts, parts[1:], strict=False)])
    return shapes


def codes(dbf: bytes, field: str) -> list[str]:
    count, header, size = struct.unpack("<IHH", dbf[4:12])
    columns, position = {}, 1
    for start in range(32, header - 1, 32):
        name = dbf[start : start + 11].split(b"\0")[0].decode("ascii")
        columns[name] = (position, dbf[start + 16])
        position += dbf[start + 16]
    at, width = columns[field]
    records = (dbf[header + i * size : header + (i + 1) * size] for i in range(count))
    return [record[at : at + width].decode("ascii").strip() for record in records]


def boundaries(limiti: zipfile.ZipFile) -> dict[str, list[list[tuple[float, float]]]]:
    shapes = polygons(limiti.read(f"{SHAPES}.shp"))
    return dict(zip(codes(limiti.read(f"{SHAPES}.dbf"), "PRO_COM_T"), shapes, strict=True))


def coordinates(rings: list[list[tuple[float, float]]]) -> tuple[float, float]:
    lat, lon = utm32_to_latlon(*centroid(rings))
    return round(lat, 4), round(lon, 4)


def sheet_rows(xlsx: zipfile.ZipFile) -> list[dict[str, str]]:
    """The first sheet's rows, keyed by the header row's text."""
    strings = [
        "".join(text.text or "" for text in item.iter(f"{SHEET}t"))
        for item in ElementTree.fromstring(xlsx.read("xl/sharedStrings.xml"))
    ]
    table = []
    for row in ElementTree.fromstring(xlsx.read("xl/worksheets/sheet1.xml")).iter(f"{SHEET}row"):
        cells = {}
        for cell in row.iter(f"{SHEET}c"):
            value = cell.find(f"{SHEET}v")
            if value is not None and value.text is not None:
                column = cell.get("r", "").rstrip("0123456789")
                cells[column] = strings[int(value.text)] if cell.get("t") == "s" else value.text
        table.append(cells)
    header, *rows = table
    return [{name: row.get(column, "") for column, name in header.items()} for row in rows]


def build(elenco: zipfile.ZipFile, limiti: zipfile.ZipFile) -> dict[str, object]:
    shapes = boundaries(limiti)
    provinces: dict[str, dict[str, str]] = {}
    municipalities = []
    for row in sheet_rows(elenco):
        code, name, other, province, capital, sigla = (row[COLUMNS[key]] for key in COLUMNS)
        rings = shapes.pop(code) if code in shapes else [r for old in MERGED[code] for r in shapes.pop(old)]
        lat, lon = coordinates(rings)
        entry: dict[str, object] = {"name": name, "province": sigla, "lat": lat, "lon": lon}
        if other:
            entry["aliases"] = other.split("/")
        municipalities.append(entry)
        known = provinces.setdefault(sigla, {"name": province})
        if capital == "1" and SEATS.get(sigla, name) == name:
            if "capital" in known:
                raise ValueError(f"{sigla} has several capitals; name its seat in SEATS")
            known["capital"] = name
    if shapes:
        print(f"absorbed into other comuni since the boundaries' date: {', '.join(sorted(shapes))}")
    source = (
        f"ISTAT, Elenco dei comuni italiani and Confini delle unità amministrative a fini statistici "
        f"(1 January 2026), CC BY 4.0, {ELENCO_URL} and {LIMITI_URL}, fetched {date.today().isoformat()}; "
        "coordinates are boundary centroids computed by wwft"
    )
    return {"municipalities_source": source, "provinces": provinces, "municipalities": municipalities}


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:
        return bytes(response.read())


def main() -> None:
    if len(sys.argv) == 3:
        elenco_bytes, limiti_bytes = Path(sys.argv[1]).read_bytes(), Path(sys.argv[2]).read_bytes()
    else:
        elenco_bytes, limiti_bytes = _fetch(ELENCO_URL), _fetch(LIMITI_URL)
    with (
        zipfile.ZipFile(io.BytesIO(elenco_bytes)) as elenco,
        zipfile.ZipFile(io.BytesIO(limiti_bytes)) as limiti,
    ):
        data = build(elenco, limiti)
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    OUT.write_bytes(gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0))
    print(f"{len(data['municipalities'])} comuni -> {OUT} ({OUT.stat().st_size} bytes)")  # type: ignore[arg-type]


if __name__ == "__main__":
    main()
