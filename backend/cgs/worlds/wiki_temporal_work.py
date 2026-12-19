"""Private, bounded checkpoints for source-pinned temporal calculation."""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from hashlib import sha256
from functools import wraps
import json

from django.core.serializers.json import DjangoJSONEncoder
from cgs.api import CgsError

from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_regions import RegionProgress


_active = ContextVar("wiki_temporal_continuation", default=None)
_prepared = ContextVar("wiki_prepared_temporal", default=None)


def profile_error(error):
    return CgsError(413, "TEMPORAL_PROFILE_LIMIT",
        f"This pinned temporal provider exceeds its {error.boundary} limit. Narrow the scope or use a compatible larger profile.")


def bounded_temporal_profile(function):
    @wraps(function)
    def checked(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except TemporalProfileExceeded as error:
            raise profile_error(error) from error
    return checked


@contextmanager
def prepared_temporal(mode):
    token = _prepared.set(mode)
    try:
        yield
    finally:
        _prepared.reset(token)


def preparing_temporal():
    return _prepared.get()


@contextmanager
def continuing_temporal(continuation):
    token = _active.set(continuation)
    try:
        yield
    finally:
        _active.reset(token)


def temporal_continuation():
    return _active.get()


class TemporalContinuation:
    def __init__(self, state, budget):
        self.state = deepcopy(state or {"version": 1})
        if self.state.get("version") != 1:
            raise ValueError("Retain the compatible private temporal work reader.")
        self.budget = budget

    def bind(self, descriptor):
        digest = sha256(json.dumps(descriptor, cls=DjangoJSONEncoder,
            sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if self.state.get("input") not in (None, digest):
            raise ValueError("A temporal continuation cannot cross principal, source or calculation inputs.")
        if "input" not in self.state:
            self.store("input", digest)

    def store(self, key, value):
        self._commit({**self.state, key: value}, value)

    def _commit(self, proposed, value):
        encoded = json.dumps(proposed, cls=DjangoJSONEncoder, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode()) > self.budget.limits["bytes"]:
            raise TemporalProfileExceeded("temporal retained checkpoint bytes")
        self.budget.retain(value)
        self.state = json.loads(encoded)

    def inventory(self):
        return deepcopy(self.state.get("inventory"))

    def capture_inventory(self, snapshot, *, reset_response_pieces=False):
        # Added reads may constrain a formerly feasible region. Discard the
        # region prefix whenever the captured input graph grows.
        proposed = {key: value for key, value in self.state.items() if key not in ("inventory", "regions", "capture", "grant_inputs", "question_inputs", "projection", "authority_inventory", "authority_families")}
        if reset_response_pieces:
            proposed.pop("response_pieces", None)
        self._commit({**proposed, "inventory": snapshot}, snapshot)

    def progress(self):
        return RegionProgress(deepcopy(self.state.get("regions")), lambda state: self.store("regions", state))


class TemporalValidationContinuation(TemporalContinuation):
    def __init__(self, identity, state, baseline, budget):
        super().__init__(state, budget)
        self.identity, self.baseline = str(identity), baseline
        self.outputs, self.completed = {"records": [], "contexts": []}, 0
        self.before_checks = budget.completed_checks

    def capture(self, wiki):
        from django.core import serializers
        from .models import WikiRuleEvaluation
        from .wiki_pending_saves import capture_outputs
        outputs = capture_outputs(wiki, self.baseline)
        root = WikiRuleEvaluation.objects.filter(check_id=self.identity, source_edit=wiki.edit_counter + 1).first()
        if root is not None and str(root.pk) not in {row["pk"] for row in outputs["records"]}:
            outputs["records"].extend(serializers.serialize("python", [root]))
        normalized = json.loads(json.dumps(outputs, cls=DjangoJSONEncoder))
        self.budget.retain(normalized)
        self.outputs = normalized
        self.completed = self.budget.completed_checks - self.before_checks
