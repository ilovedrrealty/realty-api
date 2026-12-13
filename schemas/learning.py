"""Private, bounded learning progress; no authorization roles or credentials."""
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CURRICULUM_VERSION = "dr-learning-2026-12-13-v1"
LearningTrack = Literal["realtor", "buyer", "seller", "investor", "renter", "landlord",
                        "property_manager", "professional", "admin", "all"]
LessonId = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")]
AnswerIndex = Annotated[int, Field(strict=True, ge=0, le=7)]
Answers = Annotated[list[AnswerIndex], Field(min_length=3, max_length=3)]
Score = Annotated[int, Field(strict=True, ge=0, le=3)]


class LessonProgress(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    read_completed: bool = False
    best_score: Score | None = None
    last_score: Score | None = None
    last_answers: Answers | None = None
    attempts: int = Field(default=0, strict=True, ge=0, le=1_000_000)
    complete: bool = False

    @model_validator(mode="after")
    def coherent_result(self):
        if self.attempts == 0:
            if any(value is not None for value in (self.best_score, self.last_score, self.last_answers)):
                raise ValueError("Unattempted lesson cannot have quiz results")
        elif (self.best_score is None or self.last_score is None or self.last_answers is None
              or self.best_score < self.last_score):
            raise ValueError("Attempted lesson requires coherent quiz results")
        if self.complete != (self.read_completed and self.best_score is not None and self.best_score >= 2):
            raise ValueError("Completion must match reading and practice score")
        return self


class LearningProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(strict=True, ge=0, le=2_147_483_647)
    curriculum_version: str
    selected_track: LearningTrack
    lessons: dict[LessonId, LessonProgress] = Field(default_factory=dict, max_length=250)
    updated_at: datetime | None = None


class LearningWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_version: int = Field(strict=True, ge=0, le=2_147_483_646)
    curriculum_version: str = Field(min_length=1, max_length=80)
    selected_track: LearningTrack
    lesson_id: LessonId | None = None
    read_completed: bool | None = None
    answers: Answers | None = None

    @model_validator(mode="after")
    def meaningful_lesson_change(self):
        if self.lesson_id is None:
            if self.read_completed is not None or self.answers is not None:
                raise ValueError("A lesson is required for reading or quiz updates")
        elif self.read_completed is None and self.answers is None:
            raise ValueError("Choose a reading or quiz update")
        return self


class StoredLearningProgress(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["learning-progress-v1"]
    curriculum_version: str = Field(min_length=1, max_length=80)
    selected_track: LearningTrack
    lessons: dict[LessonId, LessonProgress] = Field(default_factory=dict, max_length=250)
