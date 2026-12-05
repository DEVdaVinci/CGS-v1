"""Opt-in performance events for local diagnosis. Measure without retaining SQL or request data."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from time import perf_counter
from uuid import uuid4

from django.conf import settings
from django.db import connection


_active = ContextVar("cgs_performance_event", default=None)
PREFIX = "CGS_PERF "
CHILD_FD = "CGS_PERFORMANCE_CHILD_FD"


def enabled():
    return settings.CGS_PERFORMANCE_LOG


@contextmanager
def child_output(env):
    fd = None
    if enabled():
        try:
            fd = os.dup(1)
        except OSError:
            pass
    if fd is None:
        env.pop(CHILD_FD, None)
        yield ()
        return
    try:
        env[CHILD_FD] = str(fd)
        yield (fd,)
    finally:
        os.close(fd)


@dataclass
class Timing:
    name: str
    start: float = field(default_factory=perf_counter)
    sql_count: int = 0
    sql_ms: float = 0

    def fields(self, origin):
        return {
            "name": self.name,
            "offset_ms": round((self.start - origin) * 1000, 3),
            "duration_ms": round((perf_counter() - self.start) * 1000, 3),
            "sql_count": self.sql_count,
            "sql_ms": round(self.sql_ms, 3),
        }


@dataclass
class Event:
    root: Timing
    fields: dict
    stages: list = field(default_factory=list)
    current: Timing | None = None

    def sql(self, execute, sql, params, many, context):
        started = perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            elapsed_ms = (perf_counter() - started) * 1000
            self.root.sql_count += 1
            self.root.sql_ms += elapsed_ms
            if self.current:
                self.current.sql_count += 1
                self.current.sql_ms += elapsed_ms


def record(**fields):
    event = _active.get()
    if event is not None:
        event.fields.update(fields)


@contextmanager
def stage(name):
    event = _active.get()
    if event is None:
        yield
        return
    timing = Timing(name)
    previous, event.current = event.current, timing
    try:
        yield
    finally:
        event.stages.append(timing.fields(event.root.start))
        event.current = previous


@contextmanager
def measure(name, *, count_sql=True, **fields):
    if not enabled():
        yield
        return
    root = Timing(name)
    event = Event(root, {
        "schema": 1, "id": str(uuid4()), "started_at": datetime.now(timezone.utc).isoformat(),
        "build": settings.CGS_PERFORMANCE_BUILD, "environment": settings.CGS_PERFORMANCE_ENVIRONMENT,
        **fields,
    })
    token = _active.set(event)
    try:
        if count_sql:
            with connection.execute_wrapper(event.sql):
                yield
        else:
            yield
    except BaseException:
        event.fields["outcome"] = "error"
        raise
    finally:
        _active.reset(token)
        try:
            row = {**event.fields, **root.fields(root.start), "stages": event.stages}
            os.write(int(os.environ.get(CHILD_FD, "1")), (PREFIX + json.dumps(row) + "\n").encode())
        except (OSError, ValueError):
            # A closed log sink must not change application or worker outcomes.
            pass


class PerformanceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not enabled() or not request.path_info.startswith("/api/"):
            return self.get_response(request)
        with measure("request", method=request.method):
            response = self.get_response(request)
            match = request.resolver_match
            record(route=match.view_name if match else "unmatched", status=response.status_code)
            return response
