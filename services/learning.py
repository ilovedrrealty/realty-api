"""Account-owned practice progress in one reserved existing JSONB record.

This is internal education, not a licensing or certification system. Reading a
record never creates it, sends a provider message, or changes account access.
"""
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from pydantic import ValidationError

from models.research_workspace import ResearchWorkspace
from models.user import User
from schemas.learning import (CURRICULUM_VERSION, LearningProgress, LearningWrite,
                              LessonProgress, StoredLearningProgress)
from utils.learning_storage import LEARNING_KIND, learning_workspace_id

CATALOG_PATH = Path(__file__).resolve().parents[1] / "data/learning_assessments.json"
CONFLICT = "Learning progress changed or cannot be updated. Reload before saving."
EDITION_CONFLICT = "Saved learning progress belongs to a different curriculum edition. It has not been changed."


class CatalogUnavailable(ValueError):
    pass


@dataclass(frozen=True)
class Assessment:
    correct: tuple[int, int, int]
    option_counts: tuple[int, int, int]


@dataclass(frozen=True)
class Curriculum:
    version: str
    lessons: dict[str, Assessment]


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CatalogUnavailable("Duplicate key")
        result[key] = value
    return result


def parse_catalog(raw: bytes) -> Curriculum:
    try:
        if not 1 <= len(raw) <= 65_536:
            raise ValueError()
        value = json.loads(raw, object_pairs_hook=_unique_pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if (not isinstance(value, dict) or set(value) != {"version", "lessons"}
                or value["version"] != CURRICULUM_VERSION or not isinstance(value["lessons"], dict)
                or not 1 <= len(value["lessons"]) <= 250):
            raise ValueError()
        lessons = {}
        for identifier, item in value["lessons"].items():
            if (not isinstance(identifier, str) or len(identifier) > 80
                    or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", identifier)
                    or not isinstance(item, dict) or set(item) != {"correct", "option_counts"}):
                raise ValueError()
            correct, counts = item["correct"], item["option_counts"]
            if (not isinstance(correct, list) or not isinstance(counts, list)
                    or len(correct) != 3 or len(counts) != 3
                    or any(type(count) is not int or not 2 <= count <= 8 for count in counts)
                    or any(type(answer) is not int or not 0 <= answer < count
                           for answer, count in zip(correct, counts))):
                raise ValueError()
            lessons[identifier] = Assessment(tuple(correct), tuple(counts))
        return Curriculum(value["version"], lessons)
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise CatalogUnavailable("Learning catalog is unavailable") from exc


def get_catalog() -> Curriculum:
    try:
        if CATALOG_PATH.is_symlink() or not CATALOG_PATH.is_file() or CATALOG_PATH.stat().st_size > 65_536:
            raise CatalogUnavailable("Learning catalog is unavailable")
        return parse_catalog(CATALOG_PATH.read_bytes())
    except OSError as exc:
        raise CatalogUnavailable("Learning catalog is unavailable") from exc


def _default_track(role: str) -> str:
    return {"realtor": "realtor", "agent": "realtor", "owner": "seller",
            "seller": "seller", "buyer": "buyer"}.get(role, "all")


def _row(db, user, *, lock=False):
    identifier = learning_workspace_id(user.id)
    query = db.query(ResearchWorkspace).filter(ResearchWorkspace.id == identifier,
                                               ResearchWorkspace.user_id == user.id)
    row = (query.with_for_update() if lock else query).first()
    if row is None:
        # Only inspect existence, never another owner's data, on a UUID collision.
        if db.query(ResearchWorkspace.id).filter(ResearchWorkspace.id == identifier).first() is not None:
            raise HTTPException(409, CONFLICT)
        return None
    if not isinstance(row.data, dict) or row.data.get("kind") != LEARNING_KIND:
        raise HTTPException(409, CONFLICT)
    return row


def _stored(row, catalog: Curriculum) -> StoredLearningProgress:
    try:
        value = StoredLearningProgress.model_validate(row.data)
    except ValidationError as exc:
        raise HTTPException(409, CONFLICT) from exc
    if value.curriculum_version != catalog.version or set(value.lessons) - set(catalog.lessons):
        # Preserve an earlier/newer edition intact; never silently reset it.
        raise HTTPException(409, EDITION_CONFLICT)
    for identifier, progress in value.lessons.items():
        if progress.last_answers is not None:
            assessment = catalog.lessons[identifier]
            if (any(answer >= count for answer, count in zip(progress.last_answers, assessment.option_counts))
                    or progress.last_score != sum(answer == correct for answer, correct
                                                  in zip(progress.last_answers, assessment.correct))):
                raise HTTPException(409, CONFLICT)
    return value


def _response(row, value: StoredLearningProgress) -> LearningProgress:
    return LearningProgress(version=row.version, curriculum_version=value.curriculum_version,
                            selected_track=value.selected_track, lessons=value.lessons,
                            updated_at=row.updated_at)


def read_progress(db, user) -> LearningProgress:
    catalog = get_catalog()
    row = _row(db, user)
    if row is None:
        return LearningProgress(version=0, curriculum_version=catalog.version,
                                selected_track=_default_track(user.role), lessons={})
    return _response(row, _stored(row, catalog))


def save_progress(db, user, body: LearningWrite) -> LearningProgress:
    catalog = get_catalog()
    if body.curriculum_version != catalog.version:
        raise HTTPException(422, "Reload the current learning curriculum before saving.")
    assessment = catalog.lessons.get(body.lesson_id) if body.lesson_id else None
    if body.lesson_id and assessment is None:
        raise HTTPException(422, "Choose a lesson from the current curriculum.")
    if body.answers is not None and any(answer >= count for answer, count
                                         in zip(body.answers, assessment.option_counts)):
        raise HTTPException(422, "Choose a valid answer for each practice question.")

    # A single account lock serializes first saves as well as subsequent updates.
    actor = db.query(User).filter(User.id == user.id).with_for_update().first()
    if actor is None or not actor.email_verified or actor.status != "active":
        raise HTTPException(403, "An active verified account is required.")
    row = _row(db, actor, lock=True)
    if body.expected_version != (row.version if row else 0):
        raise HTTPException(409, CONFLICT)
    value = (_stored(row, catalog) if row else StoredLearningProgress(
        kind=LEARNING_KIND, curriculum_version=catalog.version,
        selected_track=body.selected_track, lessons={}))
    if row and row.version >= 2_147_483_647:
        raise HTTPException(409, CONFLICT)
    value.selected_track = body.selected_track
    if body.lesson_id:
        lesson = value.lessons.get(body.lesson_id, LessonProgress()).model_dump()
        if body.read_completed is not None:
            lesson["read_completed"] = body.read_completed
        if body.answers is not None:
            if lesson["attempts"] >= 1_000_000:
                raise HTTPException(409, "This lesson has reached its saved practice-attempt limit.")
            score = sum(answer == correct for answer, correct in zip(body.answers, assessment.correct))
            lesson.update(last_score=score, last_answers=list(body.answers),
                          best_score=max(lesson["best_score"] or 0, score), attempts=lesson["attempts"] + 1)
        lesson["complete"] = bool(lesson["read_completed"] and lesson["best_score"] is not None
                                  and lesson["best_score"] >= 2)
        value.lessons[body.lesson_id] = LessonProgress.model_validate(lesson)
    now = datetime.now(timezone.utc)
    if row is None:
        row = ResearchWorkspace(id=learning_workspace_id(actor.id), user_id=actor.id,
                                title="Learning progress", version=1, data=value.model_dump(mode="json"),
                                created_at=now, updated_at=now)
        db.add(row)
    else:
        row.data = value.model_dump(mode="json")
        row.version += 1
        row.updated_at = now
    db.commit()
    db.refresh(row)
    return _response(row, value)
