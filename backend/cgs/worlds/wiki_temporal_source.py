"""Trusted internal view of a proposed canonical source during validation."""

from contextlib import contextmanager
from contextvars import ContextVar


_proposed = ContextVar("wiki_proposed_temporal_source", default=None)


@contextmanager
def proposed_temporal_source(world_id, base_edit):
    if type(base_edit) is not int or base_edit < 0:
        raise ValueError("A proposed source needs its explicit base revision.")
    value = (str(world_id), base_edit)
    previous = _proposed.get()
    if previous is not None and previous != value:
        raise ValueError("Do not mix proposed worlds or source revisions.")
    token = _proposed.set(value)
    try:
        yield
    finally:
        _proposed.reset(token)


def temporal_visible_source(world_id, source_edit, *, nested):
    proposed = _proposed.get()
    if proposed is None:
        return source_edit
    if proposed != (str(world_id), source_edit) or not nested:
        raise ValueError("A proposed temporal read must share its canonical write transaction and source.")
    return source_edit + 1
