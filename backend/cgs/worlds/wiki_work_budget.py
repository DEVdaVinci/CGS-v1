"""Shared parent accounting for native Wiki validation and its nested calls."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from time import monotonic
from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import OperationalError, connection


_active = ContextVar("wiki_work_budget", default=None)
_checking = ContextVar("wiki_candidate_check", default=False)


class WorkBudgetExceeded(Exception):
    def __init__(self, boundary):
        self.boundary = boundary
        super().__init__(f"The shared {boundary} budget was reached; this scope is unfinished.")


class CandidateInputsPending(Exception):
    """A pure candidate needs captured inputs before it can be attempted."""


def profile(worker=False):
    prefix = "WIKI_WORK_" if worker else "WIKI_INTERACTIVE_"
    defaults = {"nodes": 131072, "queries": 32768, "bytes": 16 * 1024 * 1024, "seconds": 30} if worker else {
        "nodes": 65536, "queries": 16384, "bytes": 8 * 1024 * 1024, "seconds": 15}
    defaults["checks"] = 256
    values = {key: max(1, getattr(settings, prefix + key.upper(), value)) for key, value in defaults.items()}
    values["checks"] = min(256, values["checks"])
    return values


class WorkBudget:
    def __init__(self, limits):
        self.limits = {"checks": 256, **limits}
        self.limits["checks"] = min(256, max(1, self.limits["checks"]))
        self.nodes = self.queries = self.bytes = self.checks = self.completed_checks = 0
        self.started = monotonic()

    def charge(self, key, amount=1):
        if monotonic() - self.started >= self.limits["seconds"]:
            raise WorkBudgetExceeded("elapsed time")
        value = getattr(self, key) + amount
        if value > self.limits[key]:
            raise WorkBudgetExceeded(key)
        setattr(self, key, value)

    def retain(self, value):
        for fragment in DjangoJSONEncoder(separators=(",", ":")).iterencode(value):
            self.charge("bytes", len(fragment.encode("utf-8")))

    def execute(self, execute, sql, params, many, context):
        # Never intercept savepoint/rollback control: exhausted work must always
        # be able to unwind its transaction and preserve the prior checkpoint.
        try:
            if sql.lstrip().split(None, 1)[0].upper() in ("SELECT", "WITH", "INSERT", "UPDATE", "DELETE"):
                self.charge("queries")
                if connection.in_atomic_block:
                    self.charge("queries")
                    remaining = max(1, int((self.limits["seconds"] - (monotonic() - self.started)) * 1000))
                    execute("SELECT set_config('statement_timeout', %s, true)", [str(remaining)], False, context)
            return execute(sql, params, many, context)
        except OperationalError as error:
            if getattr(error.__cause__, "sqlstate", None) == "57014":
                # The database has aborted this transaction even though callers
                # receive our recoverable budget exception. Let atomic unwind
                # before any timeout restoration or checkpoint SQL is attempted.
                if connection.in_atomic_block:
                    connection.set_rollback(True)
                raise WorkBudgetExceeded("elapsed time") from error
            raise

    def evidence(self):
        return {"limits": self.limits, "nodes": self.nodes, "queries": self.queries,
            "checks": self.checks, "completed_checks": self.completed_checks,
            "retained_bytes": self.bytes, "seconds": round(monotonic() - self.started, 6)}


@contextmanager
def work_budget(budget):
    existing = _active.get()
    if existing is not None:
        yield existing
        return
    previous_timeout = None
    if connection.in_atomic_block:
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('statement_timeout')")
            previous_timeout = cursor.fetchone()[0]
    token = _active.set(budget)
    try:
        with connection.execute_wrapper(budget.execute):
            yield budget
    finally:
        try:
            # A successful partial publication commits its prefix in the same
            # transaction. Do not leave its nearly exhausted SQL timeout on the
            # small authorization/checkpoint writes that follow the budget.
            if previous_timeout is not None and connection.in_atomic_block and not connection.needs_rollback:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT set_config('statement_timeout', %s, true)", [previous_timeout])
        finally:
            _active.reset(token)


def charge_nodes(amount=1):
    budget = _active.get()
    if budget is not None:
        budget.charge("nodes", amount)


def retain_output(value):
    budget = _active.get()
    if budget is not None:
        budget.retain(value)


def current_budget():
    return _active.get()


def remaining_checks():
    budget = _active.get()
    return max(0, budget.limits["checks"] - budget.checks) if budget is not None else 256


@contextmanager
def candidate_scope():
    if _checking.get():
        yield
        return
    budget = _active.get()
    if budget is not None:
        budget.charge("checks")
    token = _checking.set(True)
    try:
        yield
        if budget is not None:
            budget.completed_checks += 1
    except CandidateInputsPending:
        if budget is not None:
            # Keep all actual node, query, byte and elapsed costs. Only the
            # unfinished candidate reservation is available for its retry.
            budget.checks -= 1
        raise
    finally:
        _checking.reset(token)


def candidate_check(function):
    @wraps(function)
    def checked(*args, **kwargs):
        with candidate_scope():
            return function(*args, **kwargs)
    return checked


def begin_candidate_check():
    budget = _active.get() if not _checking.get() else None
    if budget is not None:
        budget.charge("checks")
    return budget


def complete_candidate_check(budget):
    if budget is not None:
        budget.completed_checks += 1
