"""Joint known-body order cases across typed authority families."""
from itertools import product
from .wiki_actor_authority_lineage import derive_initial_anchors
from .wiki_actor_authority_multiple_journal import derive_multiple_journal, derive_typed_journal
from .wiki_authority import AuthorityProfileExceeded
from .wiki_expressions import InvalidExpression
from .wiki_work_budget import charge_nodes

LINKED_JOURNAL_PROFILE = "cgs.taught-linked-journal.v1"
MAX_LINKED_CASES = 64


def derive_linked_journals(records, lesson_evidence):
    lineage = derive_initial_anchors(records, lesson_evidence)
    correctors = {identity for item in lineage["unresolved_corrections"] for identity in item["corrections"]}
    families = sorted({row["definition"]["family"] for row in records if row["id"] in correctors})
    if not families:
        return None
    if len(families) == 1 and all(row["definition"].get("result_domain") == "waiver"
            for row in records if row["definition"]["family"] == families[0]):
        return derive_multiple_journal(records, lesson_evidence)
    journals = []
    for family in families:
        charge_nodes()
        rows = [row for row in records if row["definition"]["family"] == family]
        journal = derive_typed_journal(rows, lesson_evidence)
        if journal is None:
            raise InvalidExpression("Retain each linked journal's identified missing records.")
        journals.append(journal)
    total = 1
    for journal in journals:
        total *= len(journal["cases"])
        if total > MAX_LINKED_CASES:
            raise AuthorityProfileExceeded("The linked journal exceeds its 64-joint-case profile.")
    cases = []
    for combination in product(*(journal["cases"] for journal in journals)):
        charge_nodes()
        cases.append({"hypothesis": {journal["family"]: case["hypothesis"] for journal, case in zip(journals, combination)},
            "order": {"orders": {journal["family"]: case["order"] for journal, case in zip(journals, combination)}}})
    references = {hole["id"]: journal["family"] for journal in journals for hole in journal["holes"]}
    return {"kind": "taught_linked_journal_order", "version": 1, "profile": LINKED_JOURNAL_PROFILE,
        "journals": journals, "reference_families": references, "cases": cases}
