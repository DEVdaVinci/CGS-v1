"""Shared parent accounting for native Wiki validation and its nested calls."""

from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import OperationalError, connection


_active = ContextVar("wiki_work_budget", default=None)


class WorkBudgetExceeded(Exception):
    def __init__(self, boundary):
        self.boundary = boundary
        super().__init__(f"The shared {boundary} budget was reached; this scope is unfinished.")


def profile(worker=False):
    prefix = "WIKI_WORK_" if worker else "WIKI_INTERACTIVE_"
    defaults = {"nodes": 131072, "queries": 32768, "bytes": 16 * 1024 * 1024, "seconds": 30} if worker else {
        "nodes": 65536, "queries": 16384, "bytes": 8 * 1024 * 1024, "seconds": 15}
    return {key: max(1, getattr(settings, prefix + key.upper(), value)) for key, value in defaults.items()}


class WorkBudget:
    def __init__(self, limits):
        self.limits = limits
        self.nodes = self.queries = self.bytes = 0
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
        if sql.lstrip().split(None, 1)[0].upper() in ("SELECT", "WITH", "INSERT", "UPDATE", "DELETE"):
            self.charge("queries")
            if connection.in_atomic_block:
                self.charge("queries")
                remaining = max(1, int((self.limits["seconds"] - (monotonic() - self.started)) * 1000))
                execute("SELECT set_config('statement_timeout', %s, true)", [str(remaining)], False, context)
        try:
            return execute(sql, params, many, context)
        except OperationalError as error:
            if getattr(error.__cause__, "sqlstate", None) == "57014":
                raise WorkBudgetExceeded("elapsed time") from error
            raise

    def evidence(self):
        return {"limits": self.limits, "nodes": self.nodes, "queries": self.queries,
            "retained_bytes": self.bytes, "seconds": round(monotonic() - self.started, 6)}


@contextmanager
def work_budget(budget):
    existing = _active.get()
    if existing is not None:
        yield existing
        return
    token = _active.set(budget)
    try:
        with connection.execute_wrapper(budget.execute):
            yield budget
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
