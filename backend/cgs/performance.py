"""Opt-in diagnostics for local use without SQL text or request bodies."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import stat
import sys
from threading import Lock
from time import perf_counter_ns
from uuid import uuid4

from django.conf import settings
from django.db import connection


_active = ContextVar("cgs_performance_event", default=None)
PREFIX = "CGS_PERF "
CHILD_FD = "CGS_PERFORMANCE_CHILD_FD"
PARENT_EVENT = "CGS_PERFORMANCE_PARENT_EVENT"
CLOCK_DOMAIN = "CGS_PERFORMANCE_CLOCK_DOMAIN"
_PROCESS_CLOCK = str(uuid4())
_dropped = 0
_drop_lock = Lock()


def enabled():
    return settings.CGS_PERFORMANCE_LOG


def _clock_domain():
    # The forwarded domain is shared only by the Linux child of this process.
    if os.environ.get(PARENT_EVENT):
        return os.environ.get(CLOCK_DOMAIN) or _PROCESS_CLOCK
    return _PROCESS_CLOCK


@contextmanager
def child_output(env):
    fd = None
    if enabled():
        try:
            fd = os.dup(int(os.environ.get(CHILD_FD, "1")))
        except (OSError, ValueError):
            pass
    # A Django settings override does not cross exec on its own.
    env["CGS_PERFORMANCE_LOG"] = "1" if fd is not None else "0"
    for key in (CHILD_FD, PARENT_EVENT, CLOCK_DOMAIN):
        env.pop(key, None)
    if fd is None:
        if enabled():
            record(child_capture="unavailable")
        yield ()
        return
    try:
        env[CHILD_FD] = str(fd)
        env["CGS_PERFORMANCE_BUILD"] = settings.CGS_PERFORMANCE_BUILD
        env["CGS_PERFORMANCE_ENVIRONMENT"] = settings.CGS_PERFORMANCE_ENVIRONMENT
        if event := _active.get():
            env[PARENT_EVENT] = event.fields["id"]
            env[CLOCK_DOMAIN] = event.fields["clock_domain"]
            record(child_capture="forwarded")
        yield (fd,)
    finally:
        os.close(fd)


@dataclass
class Timing:
    name: str
    start: int = field(default_factory=perf_counter_ns)
    stage_id: int | None = None
    nested_ns: int = 0
    sql_count: int = 0
    sql_ns: int = 0

    def fields(self, origin, end):
        elapsed = end - self.start
        return {
            "name": self.name,
            "offset_ms": _milliseconds(self.start - origin),
            "duration_ms": _milliseconds(elapsed),
            "self_ms": _milliseconds(max(0, elapsed - self.nested_ns)),
            "sql_count": self.sql_count,
            "sql_ms": _milliseconds(self.sql_ns),
        }


def _milliseconds(nanoseconds):
    return round(nanoseconds / 1_000_000, 3)


@dataclass
class Event:
    root: Timing
    fields: dict
    stages: list = field(default_factory=list)
    current: Timing | None = None
    next_stage_id: int = 0

    def sql(self, execute, sql, params, many, context):
        started = perf_counter_ns()
        try:
            return execute(sql, params, many, context)
        finally:
            elapsed = perf_counter_ns() - started
            self.root.sql_count += 1
            self.root.sql_ns += elapsed
            if self.current:
                self.current.sql_count += 1
                self.current.sql_ns += elapsed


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
    event.next_stage_id += 1
    timing = Timing(name, stage_id=event.next_stage_id)
    previous, event.current = event.current, timing
    try:
        yield
    finally:
        end = perf_counter_ns()
        (previous or event.root).nested_ns += end - timing.start
        event.stages.append({
            **timing.fields(event.root.start, end),
            "stage_id": timing.stage_id,
            "parent_stage_id": previous.stage_id if previous else None,
        })
        event.current = previous


def _wire(row):
    return (PREFIX + json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _emit(row):
    global _dropped
    with _drop_lock:
        dropped, _dropped = _dropped, 0
    opened = None
    try:
        fd = int(os.environ.get(CHILD_FD, "1"))
        limit = None
        if sys.platform.startswith("linux") and stat.S_ISFIFO(os.fstat(fd).st_mode):
            # A new description keeps O_NONBLOCK away from the server's stdout.
            opened = os.open(f"/proc/self/fd/{fd}", os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            fd = opened
            limit = os.fpathconf(fd, "PC_PIPE_BUF")
        if dropped:
            row = {**row, "logger_dropped_events": dropped}
        data = _wire(row)
        if limit is not None and len(data) > limit:
            data = _wire({**row, "stages": [], "stages_omitted": len(row["stages"])})
        if (limit is not None and len(data) > limit) or os.write(fd, data) != len(data):
            raise OSError("incomplete diagnostics write")
    except (OSError, ValueError, TypeError, OverflowError):
        with _drop_lock:
            _dropped += dropped + 1
    finally:
        if opened is not None:
            os.close(opened)


@contextmanager
def measure(name, *, count_sql=True, **fields):
    if not enabled():
        yield
        return
    root = Timing(name)
    parent = _active.get()
    parent_span = (parent.current or parent.root) if parent else None
    event = Event(root, {
        "schema": 1, "timing_contract": 2, "id": str(uuid4()),
        "started_at": datetime.now(timezone.utc).isoformat(), "started_monotonic_ns": root.start,
        "clock_domain": _clock_domain(),
        "build": settings.CGS_PERFORMANCE_BUILD, "environment": settings.CGS_PERFORMANCE_ENVIRONMENT,
        "sql_scope": "inclusive_event" if count_sql else "unmeasured", **fields,
    })
    parent_id = parent.fields["id"] if parent else os.environ.get(PARENT_EVENT)
    if parent_id:
        event.fields["parent_event_id"] = parent_id
    if parent_span and parent_span.stage_id is not None:
        event.fields["parent_stage_id"] = parent_span.stage_id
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
        end = perf_counter_ns()
        _active.reset(token)
        if parent_span:
            parent_span.nested_ns += end - root.start
        _emit({**event.fields, **root.fields(root.start, end), "stages": event.stages})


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
