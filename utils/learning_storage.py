"""Identify the one private learning record without hiding ordinary research."""
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import and_, not_
from models.research_workspace import ResearchWorkspace

LEARNING_KIND = "learning-progress-v1"


def learning_workspace_id(user_id: UUID) -> UUID:
    return uuid5(NAMESPACE_URL, f"https://ilovedrrealty.com/learning/progress/v1/{user_id}")


def ordinary_research_filter(user_id: UUID):
    # IS NOT DISTINCT FROM produces a boolean even when older JSON has no kind.
    # A collision with an ordinary worksheet remains visible and is never reused.
    return not_(and_(
        ResearchWorkspace.id == learning_workspace_id(user_id),
        ResearchWorkspace.data["kind"].astext.is_not_distinct_from(LEARNING_KIND),
    ))
