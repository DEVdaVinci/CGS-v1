"""Stable, request-local identities while a candidate is checked and replayed."""

from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID, uuid4, uuid5


_candidate = ContextVar("wiki_candidate_ids", default=None)


@contextmanager
def candidate_ids(seed):
    token = _candidate.set((UUID(str(seed)), {}))
    try:
        yield
    finally:
        _candidate.reset(token)


def candidate_defaults(model, args, kwargs):
    if _candidate.get() is None or args or not model.__name__.startswith("Wiki"):
        return kwargs
    kwargs = dict(kwargs)
    for field in model._meta.concrete_fields:
        if field.get_internal_type() != "UUIDField" or not field.has_default() or not callable(field.default):
            continue
        if field.attname in kwargs or field.name in kwargs or (field.primary_key and "pk" in kwargs):
            continue
        kwargs[field.attname] = candidate_id(model._meta.label_lower + ":" + field.attname)
    return kwargs


def candidate_id(namespace):
    state = _candidate.get()
    if state is None:
        return uuid4()
    seed, counters = state
    position = counters.get(namespace, 0)
    counters[namespace] = position + 1
    return uuid5(seed, namespace + ":" + str(position))
