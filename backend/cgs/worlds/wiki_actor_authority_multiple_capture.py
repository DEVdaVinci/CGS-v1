"""Captured joint journal reader; previous single-hole packets keep their reader."""
from copy import deepcopy

from .wiki_actor_authority_journal_capture import _evaluate_journal
from .wiki_actor_authority_multiple_journal import MULTIPLE_JOURNAL_PROFILE, derive_multiple_journal
from .wiki_expressions import InvalidExpression


def evaluate_multiple_journal(authority, lineage, journal):
    return _evaluate_journal(authority, lineage, journal, derive_multiple_journal)


def capture_multiple_journal(authority, lineage, journal, proof):
    return deepcopy({"kind": "actor_multiple_journal_snapshot", "version": 1, "profile": MULTIPLE_JOURNAL_PROFILE,
        "authority": authority, "lineage": lineage, "journal": journal, "proof": proof})


def replay_multiple_journal(snapshot):
    if (snapshot.get("kind"), snapshot.get("version"), snapshot.get("profile")) != (
            "actor_multiple_journal_snapshot", 1, MULTIPLE_JOURNAL_PROFILE) or snapshot.get("proof") is None:
        raise InvalidExpression("Retain this complete private joint-journal reader; unfinished work is not a conclusion.")
    result, dependencies, proof = evaluate_multiple_journal(snapshot["authority"], snapshot["lineage"], snapshot["journal"])
    if proof != snapshot["proof"]:
        raise InvalidExpression("Retain every captured joint order and conditional path.")
    return result, dependencies
