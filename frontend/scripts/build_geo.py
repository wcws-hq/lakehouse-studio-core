#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Rebuilds the built-in map geometry of the charts (frontend/src/components/charts/geo/*.json) from Natural Earth.

    python frontend/scripts/build_geo.py [--cache DIR]

Natural Earth is public domain (https://www.naturalearthdata.com/about/terms-of-use/). The raw 110m files come from the
nvkelso/natural-earth-vector mirror. Output is simplified with Douglas-Peucker and rounded to two decimals so each file stays small.
Only the standard library is used. The country files keep names and aliases: the chart matches the keys of a query result against them
(see frontend/src/components/charts/geo/regions.ts, whose `normalizeKey` must stay identical to `normalize` here).
"""
import argparse
import json
import math
import re
import unicodedata
import urllib.request
from pathlib import Path

BASE = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/"
OUT = Path(__file__).resolve().parents[1] / "src" / "components" / "charts" / "geo"


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return re.sub(r"^the ", "", s)


# Names people actually have in their data that Natural Earth spells differently.
EXTRA_ALIASES = {
    "US": ["USA", "U.S.", "U.S.A.", "United States", "America"],
    "GB": ["UK", "U.K.", "Great Britain", "Britain", "England", "Scotland", "Wales", "Northern Ireland"],
    "RU": ["Russia"],
    "CZ": ["Czechia", "Czech Republic"],
    "CI": ["Ivory Coast", "Cote d'Ivoire"],
    "MM": ["Burma"],
    "SZ": ["Swaziland", "Eswatini"],
    "MK": ["Macedonia", "North Macedonia"],
    "TR": ["Turkey", "Turkiye"],
    "KR": ["South Korea", "Korea, Republic of", "Republic of Korea", "Korea South"],
    "KP": ["North Korea", "Korea, Democratic People's Republic of", "Korea North"],
    "VN": ["Vietnam", "Viet Nam"],
    "LA": ["Laos", "Lao PDR"],
    "SY": ["Syria", "Syrian Arab Republic"],
    "IR": ["Iran", "Iran, Islamic Republic of"],
    "BO": ["Bolivia", "Bolivia, Plurinational State of"],
    "VE": ["Venezuela", "Venezuela, Bolivarian Republic of"],
    "TZ": ["Tanzania, United Republic of"],
    "CV": ["Cape Verde", "Cabo Verde"],
    "TL": ["East Timor", "Timor Leste"],
    "CD": ["DR Congo", "DRC", "Congo (Kinshasa)", "Congo, Democratic Republic of the", "Democratic Republic of the Congo"],
    "CG": ["Congo (Brazzaville)", "Republic of the Congo", "Congo, Republic of the", "Congo"],
    "PS": ["Palestine", "State of Palestine", "West Bank and Gaza", "Palestinian Territories"],
    "TW": ["Taiwan, Province of China"],
    "BN": ["Brunei Darussalam"],
    "MD": ["Moldova, Republic of"],
    "NL": ["Holland"],
    "FK": ["Falkland Islands", "Malvinas"],
    "GM": ["Gambia", "The Gambia"],
    "BS": ["Bahamas", "The Bahamas"],
    "XK": ["Kosovo"],
    "CY": ["Cyprus"],
    "RS": ["Serbia"],
    "SS": ["S. Sudan"],
}
MANUAL_CODES = {"Kosovo": ("XK", "XKX"), "N. Cyprus": ("", ""), "Somaliland": ("", "")}


def fetch(name: str, cache: Path | None) -> dict:
    if cache and (cache / name).exists():
        return json.loads((cache / name).read_text())
    with urllib.request.urlopen(BASE + name, timeout=120) as r:
        raw = r.read()
    if cache:
        cache.mkdir(parents=True, exist_ok=True)
        (cache / name).write_bytes(raw)
    return json.loads(raw)


def dp(points: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    """Douglas-Peucker over an open polyline (iterative)."""
    if len(points) < 3:
        return points
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = points[a], points[b]
        dx, dy = x2 - x1, y2 - y1
        norm = math.hypot(dx, dy)
        best, idx = 0.0, -1
        for i in range(a + 1, b):
            x, y = points[i]
            d = math.hypot(x - x1, y - y1) if norm == 0 else abs(dy * (x - x1) - dx * (y - y1)) / norm
            if d > best:
                best, idx = d, i
        if best > eps and idx > 0:
            keep[idx] = True
            stack += [(a, idx), (idx, b)]
    return [p for p, k in zip(points, keep) if k]


def ring(coords: list, eps: float) -> list | None:
    pts = [(c[0], c[1]) for c in coords]
    if pts[0] == pts[-1]:
        pts = pts[:-1]
    # split the closed ring at its two most distant vertices so both halves simplify
    far = max(range(len(pts)), key=lambda i: (pts[i][0] - pts[0][0]) ** 2 + (pts[i][1] - pts[0][1]) ** 2)
    a, b = dp(pts[: far + 1], eps), dp(pts[far:] + [pts[0]], eps)
    out = a[:-1] + b[:-1]
    out = [(round(x, 2), round(y, 2)) for x, y in out]
    dedup = [p for i, p in enumerate(out) if i == 0 or p != out[i - 1]]
    if len(dedup) < 4:
        return None
    return [list(p) for p in dedup] + [list(dedup[0])]


def polygons(geom: dict, eps: float, keep) -> list:
    polys = [geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"]
    out = []
    for poly in polys:
        if not keep(poly[0]):
            continue
        rings = [ring(r, eps) for r in poly]
        if rings[0] is not None:
            out.append([r for r in rings if r is not None])
    return out


def feature(props: dict, polys: list) -> dict:
    return {"type": "Feature", "properties": props, "geometry": {"type": "MultiPolygon", "coordinates": polys}}


def world(cache: Path | None) -> dict:
    src = fetch("ne_110m_admin_0_countries.geojson", cache)
    feats = []
    for f in src["features"]:
        p = f["properties"]
        if p["NAME"] == "Antarctica":
            continue  # a sliver on a world map of data keyed by country
        a2, a3 = p["ISO_A2_EH"], p["ISO_A3_EH"]
        if a2 in ("-99", None) or a3 in ("-99", None):
            a2, a3 = MANUAL_CODES.get(p["NAME"], ("", ""))
        name = p["NAME_LONG"]
        names = [p["NAME"], p["NAME_LONG"], p["FORMAL_EN"], p["NAME_EN"], p["BRK_NAME"], p["NAME_SORT"], p["ABBREV"], *EXTRA_ALIASES.get(a2, [])]
        seen = {normalize(name)}
        aliases = []
        for n in names:
            k = normalize(n or "")
            if k and k not in seen:
                seen.add(k)
                aliases.append(n)
        polys = polygons(f["geometry"], 0.12, lambda r: True)
        if polys:
            feats.append(feature({"name": name, "a2": a2, "a3": a3, "alias": aliases}, polys))
    return {"type": "FeatureCollection", "features": feats}


def us_states(cache: Path | None) -> dict:
    src = fetch("ne_110m_admin_1_states_provinces.geojson", cache)
    feats = []
    for f in src["features"]:
        p = f["properties"]
        # drop the Aleutian tail past the antimeridian: it would stretch the Alaska inset across the whole map
        polys = polygons(f["geometry"], 0.08, lambda r: all(c[0] < 0 for c in r))
        if polys:
            feats.append(feature({"name": p["name"], "usps": p["postal"]}, polys))
    return {"type": "FeatureCollection", "features": feats}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, default=None)
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    for name, data in (("world.json", world(args.cache)), ("us-states.json", us_states(args.cache))):
        path = OUT / name
        path.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False))
        print(f"{path}: {path.stat().st_size / 1024:.0f} KB, {len(data['features'])} features")


if __name__ == "__main__":
    main()
