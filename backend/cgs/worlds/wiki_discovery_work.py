"""Private checkpoints for one native tranche of event discovery bindings."""

import json
from contextlib import closing, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from uuid import UUID, uuid5
from django.core import serializers
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from .models import WikiDiscoveryRun
from .wiki_retention_work import NestedWorkPending
from .wiki_work_budget import WorkBudgetExceeded


_prepared = ContextVar("wiki_prepared_discovery", default=False)
_active = ContextVar("wiki_event_continuation", default=None)


@contextmanager
def prepared_discovery():
    token = _prepared.set(True)
    try:
        yield
    finally:
        _prepared.reset(token)


def preparing_discovery():
    return _prepared.get()


@contextmanager
def continuing_discovery(continuation):
    token = _active.set(continuation)
    try:
        yield
    finally:
        _active.reset(token)


def event_continuation(event):
    continuation = _active.get()
    return continuation if continuation and str(event.pk) == continuation.identity else None


def serialized(records):
    return json.loads(json.dumps(serializers.serialize("python", records), cls=DjangoJSONEncoder))


def run_state(run):
    return {"id": str(run.pk), "source_edit": run.source_edit, "last_edit": run.last_edit,
        "cursor": deepcopy(run.cursor), "checked": run.checked, "complete": run.complete}


class EventContinuation:
    def __init__(self, identity, seed, state, budget):
        self.identity, self.seed = str(identity), UUID(str(seed))
        self.state = deepcopy(state or {})
        self.budget, self.completed = budget, 0
        self.outputs = {"records": [], "contexts": [], "updates": []}

    def initialize(self, wiki, event, command, record_id):
        external = command["op"] in ("continue_rule_discovery", "restart_rule_discovery")
        if external:
            run = WikiDiscoveryRun.objects.get(pk=record_id, event=event)
        else:
            run = WikiDiscoveryRun.objects.create(pk=uuid5(self.seed, "discovery:" + self.identity),
                event=event, source_edit=wiki.edit_counter + 1, last_edit=wiki.edit_counter + 1)
        if self.state:
            saved = self.state["run"]
            if str(run.pk) != saved["id"] or run.source_edit != saved["source_edit"]:
                raise ValueError("The private discovery identity changed.")
            for field in ("cursor", "checked", "complete", "last_edit"):
                setattr(run, field, deepcopy(saved[field]))
        else:
            # Final replay creates an explicit Restart's row or obtains an
            # explicit Continue's existing row. Other events need a new row.
            rows = [] if external else serialized([run])
            self.budget.retain(rows)
            self.outputs["records"].extend(rows)
            self.state = {"run": run_state(run), "steps": 0}
        return run

    def run(self, wiki, event, command, record_id, account_id):
        from .wiki_discovery import BATCH, discovery_steps
        from .wiki_analysis_indexes import context_snapshot, publish_snapshot
        try:
            run = self.initialize(wiki, event, command, record_id)
            with closing(discovery_steps(wiki, run, account_id, BATCH - self.state["steps"])) as steps:
                while self.state["steps"] < BATCH:
                    try:
                        with transaction.atomic():
                            candidate = next(steps)
                            rows = serialized([candidate]) if candidate is not None else []
                            self.budget.retain(rows)
                    except StopIteration:
                        break
                    self.outputs["records"].extend(rows)
                    self.state["steps"] += 1
                    self.state["run"] = run_state(run)
                    self.completed += 1
            run.last_edit = wiki.edit_counter + 1
            with transaction.atomic():
                run.save(update_fields=["cursor", "checked", "complete", "last_edit"])
                context = publish_snapshot(wiki, context_snapshot(wiki, "event", event), wiki.edit_counter + 1)
                item = {"consumer": context.consumer, "identity": str(context.identity),
                    "evaluation_id": str(context.evaluation_id), "fallback_reason": context.fallback_reason,
                    "dependencies": list(context.dependencies.values("key", "subject_id", "from_tick", "until_tick"))}
                item = json.loads(json.dumps(item, cls=DjangoJSONEncoder))
                update = {"model": run._meta.label_lower, "pk": str(run.pk),
                    "fields": {field: getattr(run, field) for field in ("cursor", "checked", "complete", "last_edit")}}
                self.budget.retain({"contexts": [item], "updates": [update]})
            self.outputs["contexts"].append(item)
            self.outputs["updates"].append(update)
        except WorkBudgetExceeded as error:
            raise NestedWorkPending(str(error)) from error
