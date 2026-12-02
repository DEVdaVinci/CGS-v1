"""Source-fenced private pieces for native shared-response validation."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from uuid import UUID, uuid5
from django.core import serializers
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from cgs.api import resource_unavailable
from .models import WikiAnalysisContext, WikiResponseEvaluation, WikiRuleRevision
from .wiki import entry_for
from .wiki_candidate_ids import candidate_ids
from .wiki_retention_work import NestedWorkPending
from .wiki_work_budget import WorkBudgetExceeded


_prepared = ContextVar("wiki_prepared_responses", default=None)
_active = ContextVar("wiki_response_pieces", default=None)


@contextmanager
def prepared_responses(mode):
    token = _prepared.set(mode)
    try:
        yield
    finally:
        _prepared.reset(token)


def preparing_responses():
    return _prepared.get()


@contextmanager
def continuing_response(continuation):
    token = _active.set(continuation)
    try:
        yield
    finally:
        _active.reset(token)


def response_cache():
    return _active.get()


def response_continuation(check):
    active = response_cache()
    return active if active and str(check.check_id) == active.identity else None


def prepare_response_evidence(wiki, command):
    mode = preparing_responses()
    if mode is None:
        return None
    emission = WikiRuleRevision.objects.filter(pk=command["emission_revision"], family__entry__wiki=wiki,
        definition__purpose="emission", source_edit__lte=wiki.edit_counter + 1).first()
    if emission is None:
        raise resource_unavailable()
    for target in command["targets"]:
        entry_for(wiki, target)
    row = WikiResponseEvaluation(emission=emission, invocation_id=command["invocation_id"],
        source_edit=wiki.edit_counter + 1, tick=command["tick"], targets=command["targets"], result={})
    if mode == "candidate":
        row.save()
    elif mode != "publish":
        raise ValueError("Unknown response preparation mode.")
    return row.pk, set()


class ResponseContinuation:
    def __init__(self, identity, seed, state, budget):
        self.identity, self.seed = str(identity), UUID(str(seed))
        # Reserve the envelope/counter bytes as well as every piece and key.
        self.state = deepcopy(state or {"pieces": {}, "retained_bytes": 64})
        self.budget, self.completed = budget, 0
        self.outputs = {"records": [], "contexts": []}

    def cached(self, kind, key, producer):
        captured = self.state["pieces"].get(kind, {})
        if key in captured:
            return captured[key]
        with transaction.atomic():
            value = producer()
            encoded = json.dumps(value, cls=DjangoJSONEncoder, separators=(",", ":"))
            value_size = len(encoded.encode("utf-8"))
            size = value_size + len(json.dumps(key).encode("utf-8")) + 1
            if kind not in self.state["pieces"]:
                size += len(json.dumps(kind).encode("utf-8")) + 3 + int(bool(self.state["pieces"]))
            else:
                size += int(bool(captured))
            if self.state["retained_bytes"] + size > self.budget.limits["bytes"]:
                raise WorkBudgetExceeded("response output bytes")
            normalized = json.loads(encoded)
            self.budget.charge("bytes", size - value_size)
            self.budget.retain(normalized)
        self.state["pieces"].setdefault(kind, {})[key] = normalized
        self.state["retained_bytes"] += size
        if kind in ("invocations", "unsupported"):
            self.completed += 1
        return normalized

    def run(self, wiki, command, check, account_id):
        from .wiki_responses import preview_shared_response, selected, unsupported_response_resource, store_response_recheck
        from .wiki_expressions import InvalidExpression
        from .wiki_analysis_indexes import publish_context
        root = command["op"] == "record_response_evidence"
        emission = check.emission
        try:
            try:
                if not root:
                    emission = selected(wiki.pk, check.emission.family.entry_id, "emission", check.tick)
                resource = preview_shared_response(wiki.pk, account_id, emission.pk, check.targets,
                    check.tick, wiki.edit_counter, check.invocation_id)
            except InvalidExpression as error:
                if root:
                    raise
                resource = unsupported_response_resource(wiki, check, error)
            with transaction.atomic(), candidate_ids(uuid5(self.seed, "response:" + self.identity)):
                if root:
                    resource["result"]["frame"]["source_edit"] = wiki.edit_counter + 1
                    check.result = resource
                    check.save(update_fields=["result"])
                    saved = check
                    from .wiki_temporal_responses import attach_response_proof
                    attach_response_proof(wiki, saved, resource)
                    publish_context(wiki, "response", saved)
                else:
                    saved = store_response_recheck(wiki, command, check, emission, resource)
                records = [] if saved.source_edit != wiki.edit_counter + 1 else serializers.serialize("python", [saved])
                if records:
                    records.extend(serializers.serialize("python", saved.temporal_proofs.order_by("pk")))
                context = WikiAnalysisContext.objects.get(wiki=wiki, consumer="response", identity=check.check_id)
                piece = json.loads(json.dumps({"records": records, "contexts": [{"consumer": "response", "identity": self.identity,
                    "evaluation_id": str(context.evaluation_id), "fallback_reason": context.fallback_reason,
                    "dependencies": list(context.dependencies.values("key", "subject_id", "from_tick", "until_tick"))}]}, cls=DjangoJSONEncoder))
                self.budget.retain(piece)
            self.outputs = piece
        except WorkBudgetExceeded as error:
            raise NestedWorkPending(str(error)) from error
