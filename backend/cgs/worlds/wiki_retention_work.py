"""Private, dated checkpoints for acquisition and continuing-eligibility work."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from uuid import UUID, uuid5
from django.db import transaction
from .models import WikiRetentionEvaluation, WikiRuleRevision
from .wiki import reject
from .wiki_work_budget import WorkBudgetExceeded


_active = ContextVar("wiki_grant_continuation", default=None)


class NestedWorkPending(Exception):
    pass


def merge_outputs(target, incoming):
    records = {(row["model"], row["pk"]): row for row in target.get("records", [])}
    records.update(((row["model"], row["pk"]), row) for row in incoming.get("records", []))
    contexts = {(row["consumer"], row["identity"]): row for row in target.get("contexts", [])}
    contexts.update(((row["consumer"], row["identity"]), row) for row in incoming.get("contexts", []))
    target.update(records=list(records.values()), contexts=list(contexts.values()))
    target.setdefault("retention_decisions", {}).update(incoming.get("retention_decisions", {}))
    if "updates" in incoming:
        updates = {(row["model"], row["pk"]): row for row in target.get("updates", [])}
        updates.update(((row["model"], row["pk"]), row) for row in incoming["updates"])
        target["updates"] = list(updates.values())


@contextmanager
def continuing_grant(continuation):
    token = _active.set(continuation)
    try:
        yield
    finally:
        _active.reset(token)


def grant_continuation(grant):
    continuation = _active.get()
    return continuation if continuation and str(grant.pk) == continuation.identity else None


class GrantContinuation:
    def __init__(self, identity, seed, state, baseline, budget):
        self.identity, self.seed = str(identity), UUID(str(seed))
        self.state = deepcopy(state or {})
        self.baseline, self.budget = baseline, budget
        self.outputs = {"records": [], "contexts": [], "retention_decisions": {}}
        self.completed = 0

    def capture(self, wiki):
        from .wiki_pending_saves import capture_outputs
        piece = capture_outputs(wiki, self.baseline)
        self.budget.retain(piece)
        merge_outputs(self.outputs, piece)

    def run(self, wiki, grant, policy, *, account_id=None):
        from .wiki_grant_evaluations import record_grant_evaluation
        try:
            if not self.state.get("acquisition_done"):
                with transaction.atomic():
                    record_grant_evaluation(wiki, grant, policy, recheck=True, account_id=account_id)
                    self.capture(wiki)
                self.state["acquisition_done"] = True
                self.completed += 1
            self.retention(wiki, grant, policy, account_id=account_id)
        except WorkBudgetExceeded as error:
            raise NestedWorkPending(str(error)) from error

    def initialize_retention(self, grant):
        old = grant.retention_evaluations.order_by("-source_edit", "from_tick").first()
        has_rules = WikiRuleRevision.objects.filter(family__entry=grant.ability, definition__purpose="retention").exists()
        return {"has_rules": has_rules, "evaluated_all": not has_rules,
            "previous_source": old.source_edit if old else None, "previous_evaluation": str(old.pk) if old else None,
            "previous_count": grant.retention_evaluations.filter(source_edit=old.source_edit).count() if old else 0,
            "changed": False, "invalid": False, "emitted": 0, "first_id": None, "tail": None}

    def flush_interval(self, wiki, grant, state):
        interval = state["tail"]
        if interval is None:
            return
        previous = WikiRetentionEvaluation.objects.filter(grant=grant, source_edit=state["previous_source"],
            from_tick=interval["from_tick"]).values("from_tick", "until_tick", "status", "rules").first() if state["previous_source"] is not None else None
        identity = str(uuid5(self.seed, f"retention:{grant.pk}:{interval['from_tick']}"))
        row = {"model": WikiRetentionEvaluation._meta.label_lower, "pk": identity,
            "fields": {"grant": str(grant.pk), "source_edit": wiki.edit_counter + 1, **interval}, "_retention": str(grant.pk)}
        self.budget.retain(row)
        self.outputs["records"].append(row)
        state["changed"] |= previous != interval
        state["emitted"] += 1
        state["first_id"] = state["first_id"] or identity
        state["tail"] = None

    def retention(self, wiki, grant, policy, *, account_id=None):
        from .wiki_grant_evaluations import blocks_rating_save, evaluate_grant_rules
        from .wiki_retention import retention_ticks
        from .wiki_analysis_indexes import context_snapshot, publish_snapshot
        from .wiki_temporal_grants import grant_needs_history
        if grant_needs_history(grant, "retention"):
            from .wiki_retention import record_temporal_retention
            with transaction.atomic():
                record_temporal_retention(wiki, grant, policy, account_id)
                publish_snapshot(wiki, context_snapshot(wiki, "retention", grant), wiki.edit_counter + 1)
                self.capture(wiki)
                self.outputs["retention_decisions"][str(grant.pk)] = {
                    "changed": grant.retention_evaluations.filter(source_edit=wiki.edit_counter + 1).exists(), "complete": True}
            self.state["temporal_retention_done"] = True
            return
        if "retention" not in self.state:
            self.state["retention"] = self.initialize_retention(grant)
        state = self.state["retention"]
        if not state["evaluated_all"]:
            with closing(retention_ticks(wiki, grant, state.get("last_tick"))) as points:
                tick = next(points, None)
                while tick is not None:
                    end = next(points, None)
                    # A timed-out SQL read aborts only this leaf savepoint. Earlier
                    # pure intervals and their cursor remain available to checkpoint.
                    with transaction.atomic():
                        status, rules = evaluate_grant_rules(grant, "retention", tick, account_id=account_id)
                        interval = {"from_tick": tick, "until_tick": end, "status": status, "rules": rules}
                        self.budget.retain(interval)
                        tail = state["tail"]
                        if tail and (tail["status"], tail["rules"]) != (status, rules):
                            self.flush_interval(wiki, grant, state)
                            tail = None
                    state["tail"] = {**tail, "until_tick": end} if tail else interval
                    state["invalid"] |= blocks_rating_save(status, rules)
                    state["last_tick"] = tick
                    self.completed += 1
                    tick = end
                    if end is None:
                        state["evaluated_all"] = True
        self.flush_interval(wiki, grant, state)
        if state["has_rules"]:
            state["changed"] |= state["previous_count"] != state["emitted"]
        if state["changed"] and state["invalid"] and policy == "strict":
            reject("RETENTION_REQUIREMENT_FAILED", "Resolve continuing eligibility or save with a flag to preserve its findings.")
        snapshot = context_snapshot(wiki, "retention", grant)
        snapshot["evaluation"] = state["first_id"] if state["changed"] else state["previous_evaluation"]
        with transaction.atomic():
            publish_snapshot(wiki, snapshot, wiki.edit_counter + 1)
            self.capture(wiki)
        self.outputs["retention_decisions"][str(grant.pk)] = {"changed": state["changed"], "complete": True}
