"""Validated known and opaque issuing positions, separate from actual bodies."""
from itertools import product

from .wiki_actor_authority_lineage import derive_initial_anchors
from .wiki_actor_authority_multiple_journal import derive_typed_journal
from .wiki_authority import AuthorityProfileExceeded
from .wiki_expressions import InvalidExpression
from .wiki_work_budget import charge_nodes


OPAQUE_JOURNAL_PROFILE = "cgs.taught-opaque-authority-order.v1"
POSITIONAL_JOURNAL_PROFILE = "cgs.taught-opaque-authority-order.v2"
MAX_METADATA_CASES = 64


def derive_opaque_journals(records, lesson_evidence, *, positions=False):
    lineage = derive_initial_anchors(records, lesson_evidence)
    known = {row["id"] for row in records}
    gaps = [row for row in records if row["definition"]["purpose"] == "instrument"
        and row["supersedes"] and row["supersedes"] not in known]
    if not any(row["definition"].get("result_domain") == "issuing_authority" for row in gaps):
        return None
    correctors = {identity for item in lineage["unresolved_corrections"] for identity in item["corrections"]}
    families = sorted({row["definition"]["family"] for row in [*gaps,
        *(row for row in records if row["id"] in correctors)]})
    rows_by_family = {family: [row for row in records if row["definition"]["family"] == family] for family in families}
    issuing = {family for family, rows in rows_by_family.items()
        if all(row["definition"].get("result_domain") == "issuing_authority" for row in rows)}
    derived = {family: derive_typed_journal(rows_by_family[family], lesson_evidence, _issuing_family=family,
        _allow_positions=positions)
        for family in sorted(issuing)}
    if not any(case["order"].get("opaque_representatives") for journal in derived.values() for case in journal["cases"]):
        return None
    for family in families:
        charge_nodes()
        if family in derived:
            continue
        journal = derive_typed_journal(rows_by_family[family], lesson_evidence)
        if journal is None:
            raise InvalidExpression("Retain a compatible completion for every linked missing body.")
        derived[family] = journal
    journals = [derived[family] for family in families]
    total = 1
    for journal in journals:
        total *= len(journal["cases"])
        if total > MAX_METADATA_CASES:
            raise AuthorityProfileExceeded("The opaque issuing journal exceeds its 64-metadata-case profile.")
    cases = []
    for combination in product(*(journal["cases"] for journal in journals)):
        charge_nodes()
        cases.append({"hypothesis": {journal["family"]: case["hypothesis"] for journal, case in zip(journals, combination)},
            "order": {"orders": {journal["family"]: case["order"] for journal, case in zip(journals, combination)}}})
    positional = any(row.get("unnamed_count") for row in journals)
    return {"kind": "taught_opaque_authority_order", "version": 2 if positional else 1,
        "profile": POSITIONAL_JOURNAL_PROFILE if positional else OPAQUE_JOURNAL_PROFILE,
        "journals": journals, "reference_families": {hole["id"]: journal["family"]
            for journal in journals for hole in journal["holes"]}, "cases": cases}
