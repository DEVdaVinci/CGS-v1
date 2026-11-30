"""Visibility of a private result generation during atomic activation."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from django.db.models import Q


PARENT_MODELS = {"worlds.wikientry", "worlds.wikievent", "worlds.wikilearnedability",
    "worlds.wikirulefamily", "worlds.wikirulerevision"}
_active = ContextVar("wiki_publication_activation", default=None)


@dataclass
class Activation:
    work_id: object
    parents: dict = field(default_factory=dict)

    def reveal(self, model, identity):
        self.parents.setdefault(model._meta.label_lower, set()).add(identity)


@contextmanager
def activating_generation(work_id):
    state = Activation(work_id)
    token = _active.set(state)
    try:
        yield state
    finally:
        _active.reset(token)


def active_generation():
    return _active.get()


def published_rows(model):
    visible = Q(publication__isnull=True) | Q(publication__state="complete")
    state = active_generation()
    if state is not None:
        if model._meta.label_lower in PARENT_MODELS:
            identities = state.parents.get(model._meta.label_lower, set())
            if identities:
                visible |= Q(publication_id=state.work_id, pk__in=identities)
        else:
            visible |= Q(publication_id=state.work_id)
    return visible


def prepare_parent_save(instance, force_insert):
    """Replay creation against its exact hidden parent, without exposing it early."""
    state = active_generation()
    if state is None or instance._meta.label_lower not in PARENT_MODELS or instance.pk is None:
        return force_insert
    if instance.__class__.all_objects.filter(pk=instance.pk, publication_id=state.work_id).exists():
        instance.publication_id = state.work_id
        instance._state.adding = False
        state.reveal(type(instance), instance.pk)
        return False
    return force_insert
