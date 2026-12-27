"""Versioned public administrative geometry. No database, network or GIS import.

Geometry is the original COD-AB longitude/latitude data, not the generalized UI
asset. This validates bounded structure, not arbitrary GIS topology. Only the
hash-pinned catalogue supplies route geometries; callers cannot upload a ring.
"""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re
import stat


AREA_VERSION = "codab-dom-v1-20261218-e20b2d75b52a"
CATALOGUE_SHA256 = "809839892eacdbd8cd955cb7d7ba161962dd06102029da00799f905a2b963937"
INVALID_AREA = "Provide one supported canonical area and its matching version"
DATA_ROOT = Path(__file__).resolve().parents[1] / "data" / "canonical-areas" / AREA_VERSION
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_AREA_POINTS = 30000
MAX_COMPONENTS = 40
MAX_RINGS = 4
ID = re.compile(r"DOM(?:\.[0-9]{3}){2,4}\Z")
ISO = re.compile(r"DO-(?:0[1-9]|[12][0-9]|3[0-2])\Z")
FILE = re.compile(r"geometry-[0-9]{3}\.json\Z")
HASH = re.compile(r"[0-9a-f]{64}\Z")


class CanonicalAreaUnavailable(RuntimeError):
    """Pinned public data is unavailable or fails its integrity boundary."""


@dataclass(frozen=True)
class CanonicalGeometry:
    polygons: tuple
    west: float
    south: float
    east: float
    north: float


@dataclass(frozen=True)
class CanonicalArea:
    id: str
    version: str
    parent_id: str | None
    level: int
    geometry: CanonicalGeometry

    def applied_area(self) -> dict:
        return {"id": self.id, "version": self.version,
                "parent_id": self.parent_id, "level": self.level}


def validate_geometry(value) -> CanonicalGeometry:
    """Bounded pure validator also used by real-PG synthetic geometry tests."""
    if not isinstance(value, dict) or set(value) != {"type", "coordinates"}:
        raise ValueError(INVALID_AREA)
    kind = value["type"]
    coordinates = value["coordinates"]
    polygons = [coordinates] if kind == "Polygon" else coordinates if kind == "MultiPolygon" else None
    if not isinstance(polygons, list) or not 1 <= len(polygons) <= MAX_COMPONENTS:
        raise ValueError(INVALID_AREA)
    safe, all_points = [], []
    total = 0
    for polygon in polygons:
        if not isinstance(polygon, list) or not 1 <= len(polygon) <= MAX_RINGS:
            raise ValueError(INVALID_AREA)
        rings = []
        for ring in polygon:
            if not isinstance(ring, list) or not 4 <= len(ring) <= MAX_AREA_POINTS:
                raise ValueError(INVALID_AREA)
            points = []
            for pair in ring:
                if (not isinstance(pair, list) or len(pair) != 2
                        or any(type(n) not in (int, float) or not math.isfinite(n) for n in pair)
                        or not -73 <= pair[0] <= -67 or not 17 <= pair[1] <= 21):
                    raise ValueError(INVALID_AREA)
                total += 1
                if total > MAX_AREA_POINTS:
                    raise ValueError(INVALID_AREA)
                points.append((pair[0], pair[1]))
            if points[0] != points[-1] or len(set(points[:-1])) < 3:
                raise ValueError(INVALID_AREA)
            x0, y0 = points[0]
            area = math.fsum((a[0] - x0) * (b[1] - y0) - (b[0] - x0) * (a[1] - y0)
                             for a, b in zip(points, points[1:]))
            if not math.isfinite(area) or abs(area) <= 1e-16:
                raise ValueError(INVALID_AREA)
            rings.append(tuple(points))
            all_points.extend(points)
        safe.append(tuple(rings))
    west = min(p[0] for p in all_points)
    east = max(p[0] for p in all_points)
    south = min(p[1] for p in all_points)
    north = max(p[1] for p in all_points)
    if not west < east or not south < north:
        raise ValueError(INVALID_AREA)
    return CanonicalGeometry(tuple(safe), west, south, east, north)


def _read_file(name, expected_hash, expected_bytes=None):
    if name != "catalogue.json" and not FILE.fullmatch(name):
        raise CanonicalAreaUnavailable("CANONICAL_DATA_FILE_REFUSED")
    path = DATA_ROOT / name
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or path.is_symlink()
                or not path.resolve().is_relative_to(DATA_ROOT.resolve())
                or not 0 < info.st_size <= MAX_FILE_BYTES
                or (expected_bytes is not None and info.st_size != expected_bytes)):
            raise CanonicalAreaUnavailable("CANONICAL_DATA_FILE_REFUSED")
        raw = path.read_bytes()
        if (len(raw) != info.st_size or not HASH.fullmatch(expected_hash)
                or hashlib.sha256(raw).hexdigest() != expected_hash):
            raise CanonicalAreaUnavailable("CANONICAL_DATA_HASH_REFUSED")
        return json.loads(raw)
    except (OSError, ValueError, TypeError) as exc:
        raise CanonicalAreaUnavailable("CANONICAL_DATA_UNAVAILABLE") from exc


@lru_cache(maxsize=1)
def _catalogue():
    value = _read_file("catalogue.json", CATALOGUE_SHA256)
    try:
        if (not isinstance(value, dict) or value["version"] != AREA_VERSION
                or value["source"]["raw_zip_sha256"] != "e20b2d75b52ab7fbcf45b72f96430ef52c18f9fd6320d1e7198f9cf11a21df3c"
                or len(value["areas"]) != 573 or not isinstance(value["files"], dict)):
            raise ValueError(INVALID_AREA)
        rows, aliases, levels = {}, {}, {2: 0, 3: 0, 4: 0}
        for row in value["areas"]:
            key, level = row["id"], row["level"]
            if (not isinstance(key, str) or not ID.fullmatch(key) or key in rows
                    or type(level) is not int or level not in levels
                    or len(key.split(".")) != level + 1
                    or not isinstance(row["province_iso"], str) or not ISO.fullmatch(row["province_iso"])
                    or not FILE.fullmatch(row["file"]) or row["file"] not in value["files"]):
                raise ValueError(INVALID_AREA)
            rows[key] = row
            levels[level] += 1
            if level == 2:
                if row["parent_id"] is not None or row["province_id"] != key or row["province_iso"] in aliases:
                    raise ValueError(INVALID_AREA)
                aliases[row["province_iso"]] = key
        if levels != {2: 32, 3: 155, 4: 386} or len(aliases) != 32:
            raise ValueError(INVALID_AREA)
        for row in rows.values():
            if row["level"] > 2:
                parent = rows[row["parent_id"]]
                if (parent["level"] != row["level"] - 1 or not row["id"].startswith(parent["id"] + ".")
                        or parent["province_id"] != row["province_id"] or parent["province_iso"] != row["province_iso"]):
                    raise ValueError(INVALID_AREA)
        for name, entry in value["files"].items():
            if (not FILE.fullmatch(name) or set(entry) != {"bytes", "sha256"}
                    or type(entry["bytes"]) is not int or not 0 < entry["bytes"] <= MAX_FILE_BYTES
                    or not HASH.fullmatch(entry["sha256"])):
                raise ValueError(INVALID_AREA)
        return rows, aliases, value["files"]
    except (KeyError, ValueError, TypeError) as exc:
        raise CanonicalAreaUnavailable("CANONICAL_CATALOGUE_REFUSED") from exc


@lru_cache(maxsize=4)
def _geometry(key):
    rows, _, files = _catalogue()
    row = rows[key]
    entry = files[row["file"]]
    chunk = _read_file(row["file"], entry["sha256"], entry["bytes"])
    try:
        if chunk["version"] != AREA_VERSION or not isinstance(chunk["geometries"], dict):
            raise ValueError(INVALID_AREA)
        geometry = validate_geometry(chunk["geometries"][key])
        if [geometry.west, geometry.south, geometry.east, geometry.north] != row["bbox"]:
            raise ValueError(INVALID_AREA)
        return geometry
    except (KeyError, ValueError, TypeError) as exc:
        raise CanonicalAreaUnavailable("CANONICAL_GEOMETRY_REFUSED") from exc


def resolve_area(area_id: str, area_version: str) -> CanonicalArea:
    if (not isinstance(area_id, str) or len(area_id) > 40
            or not (ID.fullmatch(area_id) or ISO.fullmatch(area_id))
            or area_version != AREA_VERSION):
        raise ValueError(INVALID_AREA)
    rows, aliases, _ = _catalogue()
    key = aliases.get(area_id, area_id)
    if key not in rows:
        raise ValueError(INVALID_AREA)
    row = rows[key]
    return CanonicalArea(key, AREA_VERSION, row["parent_id"], row["level"], _geometry(key))
