"""Frozen conservative issuing bounds evaluated in the whole adoption graph."""
from copy import deepcopy
from functools import partial
import json

from .wiki_actor_authority_journal_capture import _evaluate_journal
from .wiki_actor_authority_opaque_journal import OPAQUE_JOURNAL_PROFILE, POSITIONAL_JOURNAL_PROFILE, derive_opaque_journals
from .wiki_actor_authority_opaque_power import InvalidOpaqueAlternative, NeedOpaqueChoice, OpaquePowerBound
from .wiki_authority import AuthorityProfileExceeded, replay_authority_question, resolve_authority_adoptions
from .wiki_authority_profiles import shared_authority_capture
from .wiki_expressions import InvalidExpression
from .wiki_work_budget import charge_nodes


MAX_BOUND_ALTERNATIVES = 256
MAX_BOUND_CHOICES = 64


def _context(journal, case):
    return {"orders": case["order"]["orders"], "reference_families": journal["reference_families"]}


def _bound_replay(authority, *, audit, _initial_anchors, _taught_journals):
    opaque = {family: order.get("opaque_representatives", []) for family, order in _taught_journals["orders"].items()}
    if shared_authority_capture(authority):
        return replay_authority_question(authority, audit=audit, _initial_anchors=_initial_anchors,
            _taught_journals=_taught_journals, _opaque_power=_RegionalBound(opaque))
    return _enumerate_bound(authority, audit=audit, opaque=opaque,
        kernel=lambda **kwargs: replay_authority_question(authority, _initial_anchors=_initial_anchors,
            _taught_journals=_taught_journals, **kwargs))


class _RegionalBound:
    def __init__(self, opaque):
        self.opaque = opaque

    def resolve_in_region(self, authority, *, region, audit, **kwargs):
        return _enumerate_bound(authority, audit=audit, opaque=self.opaque, region=region,
            kernel=lambda **controls: resolve_authority_adoptions(authority, **kwargs, **controls))


def _enumerate_bound(authority, *, audit, opaque, kernel, region=None):
    pending, completed, rejected = [{}], [], []
    while pending:
        charge_nodes()
        if len(pending) + len(completed) + len(rejected) > MAX_BOUND_ALTERNATIVES:
            raise AuthorityProfileExceeded("The opaque issuing bound exceeds its 256-alternative profile.")
        choices = pending.pop()
        if len(choices) > MAX_BOUND_CHOICES:
            raise AuthorityProfileExceeded("The opaque issuing bound exceeds its 64-choice profile.")
        details = {}
        bound = OpaquePowerBound(opaque, choices, region=region)
        try:
            result, dependencies = kernel(audit=details, _opaque_power=bound)
        except NeedOpaqueChoice as request:
            pending.extend(({**choices, request.key: False}, {**choices, request.key: True}))
            continue
        except InvalidOpaqueAlternative as error:
            rejected.append({"choices": choices, "reason": str(error)})
            continue
        if result["computation"] != "complete":
            if result["computation"] == "exhausted":
                raise AuthorityProfileExceeded("Every opaque issuing alternative must complete before a bound is established.")
            raise InvalidExpression("An opaque issuing alternative could not complete its supported calculation.")
        completed.append({"choices": choices, "calls": bound.calls, "result": result,
            "precedence": details, "dependencies": dependencies})
    if not completed:
        raise InvalidExpression("The opaque issuing bound has no consistent alternative.")
    applicability = {row["result"]["applicability"] for row in completed}
    outcomes = {json.dumps(row["result"]["outcome"], sort_keys=True) for row in completed}
    if applicability == {"outside"}:
        outcome = None
    elif applicability == {"applies"} and len(outcomes) == 1:
        outcome = deepcopy(completed[0]["result"]["outcome"])
    else:
        outcome = {"type": authority["definition"].get("result_domain", authority["definition"]["purpose"]),
            "value": {"kind": "unknown", "reason": "Permitted issuing evidence does not establish one conclusion."}}
    dependencies = list({json.dumps(item, sort_keys=True): item for row in completed for item in row["dependencies"]}.values())
    reasons = list({item["id"]: item for row in completed for item in row["result"]["reasons"]}.values())
    revisions = sorted({identity for row in completed for identity in row["result"]["revisions"]})
    from .wiki_rule_preview import project_author_result
    result = project_author_result(authority["frame"], revisions=revisions, reasons=reasons, effects=[],
        outcome=outcome, dependencies=dependencies)
    result["applicability"] = next(iter(applicability)) if len(applicability) == 1 else "undetermined"
    audit.update(profile=OPAQUE_JOURNAL_PROFILE, bound="conservative_net_effects",
        alternatives=completed, rejected=rejected)
    return result, dependencies


def evaluate_opaque_journal(authority, lineage, journal):
    derive = partial(derive_opaque_journals, positions=journal.get("version") == 2)
    return _evaluate_journal(authority, lineage, journal, derive,
        context_for_case=_context, replay_for_case=_bound_replay)


def capture_opaque_journal(authority, lineage, journal, proof):
    return deepcopy({"kind": "actor_opaque_issuing_snapshot", "version": journal["version"], "profile": journal["profile"],
        "authority": authority, "lineage": lineage, "journal": journal, "proof": proof})


def replay_opaque_journal(snapshot):
    journal = snapshot.get("journal") or {}
    if (snapshot.get("kind") != "actor_opaque_issuing_snapshot" or snapshot.get("proof") is None
            or (snapshot.get("version"), snapshot.get("profile")) not in (
                (1, OPAQUE_JOURNAL_PROFILE), (2, POSITIONAL_JOURNAL_PROFILE))
            or snapshot["version"] != journal.get("version") or snapshot["profile"] != journal.get("profile")):
        raise InvalidExpression("Retain the complete captured opaque issuing reader.")
    result, dependencies, proof = evaluate_opaque_journal(snapshot["authority"], snapshot["lineage"], snapshot["journal"])
    if proof != snapshot["proof"]:
        raise InvalidExpression("Retain the same conservative issuing alternatives and their captured evidence.")
    return result, dependencies
