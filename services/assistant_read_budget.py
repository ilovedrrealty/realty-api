"""Worker-owned absolute read budget; inactive for ordinary application sessions.

A canceled/expired HTTP await cannot terminate a Python DB thread. Its worker
keeps admission until it actually exits. Checkpoints refuse additional work or
late results; per-connection hooks also bound every assistant SQL statement by
the remaining budget instead of restarting a full timeout for each query.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import math
from threading import Event, Lock
import time
from weakref import WeakKeyDictionary

from sqlalchemy import event
from sqlalchemy.orm import Session


class BudgetUnavailable(ValueError):
    def __init__(self, code):
        self.code = code if code in {"assistant_timeout", "assistant_canceled"} else "assistant_timeout"
        super().__init__(self.code)


@dataclass(frozen=True, slots=True)
class ReadBudget:
    expires_at: float
    canceled: Event = field(default_factory=Event, repr=False)

    def remaining(self):
        if self.canceled.is_set():
            raise BudgetUnavailable("assistant_canceled")
        value = self.expires_at - time.monotonic()
        if not math.isfinite(value) or value <= 0:
            raise BudgetUnavailable("assistant_timeout")
        return value

    def checkpoint(self):
        self.remaining()

    def stop(self):
        # This is a cooperative stop request, not proof that a DB thread ended.
        self.canceled.set()


_ACTIVE = ContextVar("ildr_internal_assistant_read_budget", default=None)
_BOUND = WeakKeyDictionary()
_BOUND_LOCK = Lock()


@contextmanager
def budget_scope(budget):
    if type(budget) is not ReadBudget:
        raise BudgetUnavailable("assistant_timeout")
    budget.checkpoint()
    if _ACTIVE.get() is not None and _ACTIVE.get() is not budget:
        raise BudgetUnavailable("assistant_timeout")
    marker = _ACTIVE.set(budget)
    try:
        yield
        budget.checkpoint()
    finally:
        _ACTIVE.reset(marker)


def require_budget_scope(budget):
    if _ACTIVE.get() is not budget:
        raise BudgetUnavailable("assistant_timeout")
    budget.checkpoint()


def _bind_connection_budget(session, transaction, connection):
    budget = _ACTIVE.get()
    if budget is None:
        return
    budget.checkpoint()
    if connection.dialect.name != "postgresql":
        raise BudgetUnavailable("assistant_timeout")
    with _BOUND_LOCK:
        previous = _BOUND.get(connection)
        if previous is budget:
            return
        if previous is not None:
            raise BudgetUnavailable("assistant_timeout")
        _BOUND[connection] = budget

    def before(conn, cursor, statement, parameters, context, executemany):
        milliseconds = min(3000, max(1, int(budget.remaining() * 1000)))
        # Trusted bounded integers only; no model/request text reaches this SQL.
        # Direct DBAPI settings avoid recursively invoking this SQLAlchemy hook.
        cursor.execute(f"SET LOCAL statement_timeout = '{milliseconds}ms'")
        cursor.execute(f"SET LOCAL lock_timeout = '{min(1000, milliseconds)}ms'")

    def after(conn, cursor, statement, parameters, context, executemany):
        budget.checkpoint()

    event.listen(connection, "before_cursor_execute", before)
    event.listen(connection, "after_cursor_execute", after)


# Connection listeners belong to the short-lived SQLAlchemy Connection object,
# not the pooled DBAPI connection. A ContextVar makes other request threads a
# no-op; read sessions close/rollback normally even after a deadline has elapsed.
event.listen(Session, "after_begin", _bind_connection_budget)
