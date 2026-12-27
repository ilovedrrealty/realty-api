"""Export reviewed public COD-AB geometry to a fresh staging directory.

The transport ZIP is never copied. No database, application, GIS or network is
started. The output manifest must be reserved/reviewed before tracked copies.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from utils.canonical_areas import AREA_VERSION, validate_geometry

RAW_SHA256 = "e20b2d75b52ab7fbcf45b72f96430ef52c18f9fd6320d1e7198f9cf11a21df3c"
CHUNK_BYTES = 1900000


def digest_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def features(archive, name):
    decoder = json.JSONDecoder()
    buffer = ""
    with io.TextIOWrapper(archive.open(name), encoding="utf-8-sig") as stream:
        while '"features"' not in buffer:
            chunk = stream.read(65536)
            if not chunk or len(buffer) + len(chunk) > 262144:
                raise ValueError("SOURCE_FEATURE_HEADER_REFUSED")
            buffer += chunk
        buffer = buffer[buffer.index("[", buffer.index('"features"')) + 1:]
        while True:
            buffer = buffer.lstrip()
            if buffer.startswith(","):
                buffer = buffer[1:].lstrip()
            if buffer.startswith("]"):
                return
            try:
                obj, end = decoder.raw_decode(buffer)
            except json.JSONDecodeError:
                chunk = stream.read(65536)
                if not chunk or len(buffer) + len(chunk) > 8000000:
                    raise ValueError("SOURCE_FEATURE_SIZE_REFUSED")
                buffer += chunk
                continue
            buffer = buffer[end:]
            yield obj


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def prepare(source_zip, fe_catalogue, output):
    if digest_file(source_zip) != RAW_SHA256:
        raise ValueError("SOURCE_ARCHIVE_HASH_REFUSED")
    fe = json.loads(fe_catalogue.read_bytes())
    if fe["version"] != AREA_VERSION or len(fe["areas"]) != 573:
        raise ValueError("SHARED_CATALOGUE_REFUSED")
    shared = {row["id"]: row for row in fe["areas"]}
    if len(shared) != 573:
        raise ValueError("SHARED_CATALOGUE_DUPLICATE")
    output.mkdir(parents=True, exist_ok=False)
    destination = output / "data" / "canonical-areas" / AREA_VERSION
    destination.mkdir(parents=True)
    rows, files, payloads = [], {}, []
    current, current_size, chunk_index = {}, 0, 0
    counts, points = {2: 0, 3: 0, 4: 0}, {2: 0, 3: 0, 4: 0}

    def flush():
        nonlocal current, current_size, chunk_index
        if not current:
            return
        name = f"geometry-{chunk_index:03d}.json"
        raw = encoded({"version": AREA_VERSION, "geometries": current})
        if len(raw) > CHUNK_BYTES:
            raise ValueError("OUTPUT_CHUNK_SIZE_REFUSED")
        (destination / name).write_bytes(raw)
        files[name] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        payloads.append({"path": str((destination / name).relative_to(output)).replace("\\", "/"), **files[name]})
        current, current_size, chunk_index = {}, 0, chunk_index + 1

    with zipfile.ZipFile(source_zip) as archive:
        for level in (2, 3, 4):
            for feature in features(archive, f"dom_admin{level}.geojson"):
                p, geometry = feature["properties"], feature["geometry"]
                key = p[f"adm{level}_pcode"]
                row = shared[key]
                parent = p[f"adm{level - 1}_pcode"] if level > 2 else None
                if (row["level"] != level or row["parentId"] != parent
                        or row["provinceId"] != p["adm2_pcode"]
                        or row["sourceName"] != p[f"adm{level}_name"]):
                    raise ValueError("SHARED_SOURCE_CORE_PROJECTION_REFUSED")
                safe = validate_geometry(geometry)
                n = sum(len(ring) for polygon in safe.polygons for ring in polygon)
                counts[level] += 1
                points[level] += n
                record_size = len(json.dumps(key).encode()) + 1 + len(encoded(geometry))
                if current and current_size + record_size + 256 > CHUNK_BYTES:
                    flush()
                if key in current or any(r["id"] == key for r in rows):
                    raise ValueError("SOURCE_DUPLICATE_REFUSED")
                current[key] = geometry
                current_size += record_size + 1
                rows.append({"id": key, "name": row["name"], "level": level,
                             "parent_id": parent, "province_id": row["provinceId"],
                             "province_iso": row["provinceISO"], "file": f"geometry-{chunk_index:03d}.json",
                             "bbox": [safe.west, safe.south, safe.east, safe.north], "points": n})
    flush()
    if counts != {2: 32, 3: 155, 4: 386} or points != {2: 220333, 3: 445900, 4: 718447}:
        raise ValueError("SOURCE_COUNTS_REFUSED")
    by_id = {row["id"]: row for row in rows}
    for row in rows:
        if row["level"] > 2:
            parent = by_id[row["parent_id"]]
            if parent["level"] != row["level"] - 1 or parent["province_id"] != row["province_id"]:
                raise ValueError("SOURCE_PARENT_REFUSED")
    catalogue = {"version": AREA_VERSION, "source": {
        "publisher": "OCHA / HDX COD-AB Dominican Republic",
        "url": "https://data.humdata.org/dataset/cod-ab-dom",
        "license": "CC BY-IGO", "boundary_source_created": "2017",
        "valid_from": "2021-06-29", "resource_updated": "2026-12-18", "reviewed": "2026-12-27",
        "raw_zip_sha256": RAW_SHA256, "crs": "OGC:CRS84",
        "limitation": "Historical administrative source boundaries; resource update is not a new-boundary or cadastral claim."},
        "files": files, "areas": sorted(rows, key=lambda row: row["id"])}
    raw = encoded(catalogue)
    (destination / "catalogue.json").write_bytes(raw)
    payloads.append({"path": str((destination / "catalogue.json").relative_to(output)).replace("\\", "/"),
                     "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    manifest = {"schema": 1, "status": "OUTPUT_ONLY_DATA_RESERVATION_REQUIRED", "version": AREA_VERSION,
                "raw_zip_sha256": RAW_SHA256, "counts": counts, "points": points,
                "shared_core_projection_verified": True, "full_original_numeric_coordinates": True,
                "transport_zip_not_copied": True, "payloads": sorted(payloads, key=lambda row: row["path"])}
    (output / "CANONICAL-DATA-FILE-MANIFEST.json").write_bytes(encoded(manifest))
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-zip", required=True, type=Path)
    parser.add_argument("--fe-catalogue", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = prepare(args.source_zip, args.fe_catalogue, args.output)
    print(json.dumps({"version": AREA_VERSION, "files": len(result["payloads"]), "counts": result["counts"], "points": result["points"]}))
