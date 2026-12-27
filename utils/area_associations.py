"""Reviewed public administrative labels; never geocode or read private evidence.

This opt-in association is not a precise property position. A repeated name
within a single ancestor chain names only its least-specific named unit.
Conflicting branches and the bare Santo Domingo city/province name are omitted.
"""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import stat
import unicodedata

from utils.canonical_areas import (AREA_VERSION, CATALOGUE_SHA256, CanonicalArea,
    CanonicalAreaUnavailable, _catalogue)

ASSOCIATION_VERSION = "public-area-labels-v1-20261227"
MATCH_MODE = "recorded_or_verified"
INVALID_ASSOCIATION = "Provide one supported area match mode and matching association version with a canonical area"
DATA_SHA256 = "1bc602a1b0a3cf6c288a94c6f4cd056db2610679fb814d1ec53d51e83f4502b2"
DATA_PATH = Path(__file__).resolve().parents[1] / "data" / "canonical-areas" / (ASSOCIATION_VERSION + ".json")
ACCENTED = "áéíóúüñàèìòùâêîôûäëïöÿçÁÉÍÓÚÜÑÀÈÌÒÙÂÊÎÔÛÄËÏÖŸÇ"
UNACCENTED = "aeiouunaeiouaeiouaeioycaeiouunaeiouaeiouaeioyc"
TRANSLATION = str.maketrans(ACCENTED, UNACCENTED)


def normalize_public_label(value):
    return " ".join(unicodedata.normalize("NFC", value).split()).lower().translate(TRANSLATION)


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("DUPLICATE_RECORDED_LABEL_KEY")
        value[key] = item
    return value


@lru_cache(maxsize=1)
def _labels():
    try:
        info = DATA_PATH.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or DATA_PATH.is_symlink()
                or getattr(info, "st_file_attributes", 0) & 0x400
                or DATA_PATH.resolve() != DATA_PATH or not 0 < info.st_size <= 2 * 1024 * 1024):
            raise ValueError(INVALID_ASSOCIATION)
        raw = DATA_PATH.read_bytes()
        if len(raw) != info.st_size or hashlib.sha256(raw).hexdigest() != DATA_SHA256:
            raise ValueError(INVALID_ASSOCIATION)
        data = json.loads(raw, object_pairs_hook=_unique)
        if (type(data["schema"]) is not int or data["schema"] != 1 or data["version"] != ASSOCIATION_VERSION
                or data["canonical_area_version"] != AREA_VERSION
                or data["source"]["catalogue_sha256"] != CATALOGUE_SHA256
                or type(data["labels"]) is not list or not 1 <= len(data["labels"]) <= 10000):
            raise ValueError(INVALID_ASSOCIATION)
        rows, _, _ = _catalogue()
        labels = {}
        for row in data["labels"]:
            if type(row) is not dict or set(row) != {"label", "area_id"}:
                raise ValueError(INVALID_ASSOCIATION)
            label, node = row["label"], row["area_id"]
            if (type(label) is not str or not 1 <= len(label) <= 240
                    or label != normalize_public_label(label) or label in labels
                    or any(ord(character) < 32 for character in label)
                    or type(node) is not str or node not in rows):
                raise ValueError(INVALID_ASSOCIATION)
            labels[label] = node
        if (labels.get("puerto plata") != "DOM.003.002"
                or labels.get("sosua") != "DOM.003.002.007"
                or labels.get("cabarete") != "DOM.003.002.007.002"
                or "santo domingo" in labels
                or labels.get("punta cana") != "DOM.010.002"
                or labels.get("cap cana") != "DOM.010.002"):
            raise ValueError(INVALID_ASSOCIATION)
        return tuple(sorted(labels.items()))
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise CanonicalAreaUnavailable("RECORDED_AREA_DATA_UNAVAILABLE") from error


@dataclass(frozen=True)
class RecordedAreaAssociation:
    area_id: str
    version: str
    labels: tuple[str, ...]

    def applied_area(self, area: CanonicalArea) -> dict:
        if area.id != self.area_id or self.version != ASSOCIATION_VERSION:
            raise ValueError(INVALID_ASSOCIATION)
        return {**area.applied_area(), "match_mode": MATCH_MODE, "association_version": self.version}


def resolve_association(area: CanonicalArea, match_mode: str, association_version: str) -> RecordedAreaAssociation:
    if (not isinstance(area, CanonicalArea) or area.version != AREA_VERSION
            or match_mode != MATCH_MODE or association_version != ASSOCIATION_VERSION):
        raise ValueError(INVALID_ASSOCIATION)
    rows, _, _ = _catalogue()
    if area.id not in rows:
        raise ValueError(INVALID_ASSOCIATION)
    labels = tuple(label for label, node in _labels() if node == area.id or node.startswith(area.id + "."))
    return RecordedAreaAssociation(area.id, ASSOCIATION_VERSION, labels)
