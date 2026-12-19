"""Captured root/linked order reader, without live canonical fallbacks."""
from copy import deepcopy
from .wiki_actor_authority_journal_capture import _evaluate_journal
from .wiki_actor_authority_linked_journal import LINKED_JOURNAL_PROFILE, derive_linked_journals
from .wiki_expressions import InvalidExpression


def _context(journal, case):
    return {"orders": case["order"]["orders"], "reference_families": journal["reference_families"]}


def evaluate_linked_journal(authority, lineage, journal):
    return _evaluate_journal(authority, lineage, journal, derive_linked_journals, context_for_case=_context)


def capture_linked_journal(authority, lineage, journal, proof):
    return deepcopy({"kind": "actor_linked_journal_snapshot", "version": 1, "profile": LINKED_JOURNAL_PROFILE,
        "authority": authority, "lineage": lineage, "journal": journal, "proof": proof})


def replay_linked_journal(snapshot):
    if (snapshot.get("kind"), snapshot.get("version"), snapshot.get("profile")) != (
            "actor_linked_journal_snapshot", 1, LINKED_JOURNAL_PROFILE) or snapshot.get("proof") is None:
        raise InvalidExpression("Retain this complete linked-order reader; unfinished work is not a conclusion.")
    result, dependencies, proof = evaluate_linked_journal(snapshot["authority"], snapshot["lineage"], snapshot["journal"])
    if proof != snapshot["proof"]:
        raise InvalidExpression("Retain every captured linked history and conditional path.")
    return result, dependencies
