"""A bounded net-effect invariant over one unlinked, incompletely taught family."""
from copy import deepcopy
import json
from uuid import NAMESPACE_URL, uuid5

from .wiki_actor_authority_uncertainty import missing_waiver_completion
from .wiki_authority import AuthorityProfileExceeded, MAX_AUTHORITY_READS
from .wiki_expressions import InvalidExpression
from .wiki_temporal import SharedPlacement, TemporalProfileExceeded, UpperBound
from .wiki_temporal_expressions import _point
from .wiki_temporal_regions import RegionalValue, evaluate_regions


RELATIVE_GAP_PROFILE = "cgs.taught-relative-waiver-gap.v1"
PRIOR_ISSUER_POSSIBILITIES = ["no_governing_prior", "same_issuer", "unresolved_other_issuer"]


def _read_key(subject, field, qualifier):
    return json.dumps([subject, field, qualifier], sort_keys=True)


class _CapturedReader:
    def __init__(self, reads):
        self.reads = reads

    def read(self, subject, field, qualifier):
        key = _read_key(subject, field, qualifier)
        if key not in self.reads:
            raise InvalidExpression("Retain every permitted field consumed by this gap invariant.")
        return deepcopy(self.reads[key])


def _evaluate(snapshot):
    if (snapshot.get("kind"), snapshot.get("version"), snapshot.get("profile")) != (
            "actor_authority_relative_gap", 1, RELATIVE_GAP_PROFILE):
        raise InvalidExpression("Retain this relative-lineage invariant reader.")
    records = snapshot["records"]
    by_revision = {row["id"]: {"record": row, "lessons": snapshot["lesson_evidence"][row["id"]]} for row in records}
    from .wiki_actor_authority_lineage import derive_initial_anchors
    if (snapshot["prior_issuer_possibilities"] != PRIOR_ISSUER_POSSIBILITIES
            or snapshot["bound_semantics"] != "overapproximation_of_one_governing_waiver"
            or by_revision[snapshot["selected_revision"]]["record"]["definition"] != snapshot["definition"]
            or derive_initial_anchors(records, snapshot["lesson_evidence"]) != snapshot["derived_lineage"]):
        raise InvalidExpression("Retain the exact taught question, lineage and issuer uncertainty bound.")
    missing = [row for row in records if row["id"] in snapshot["missing"]]
    base, alternatives = missing_waiver_completion(snapshot["definition"], snapshot["bindings"], records, missing,
        by_revision, _CapturedReader(snapshot["reads"]), derived_lineage=snapshot["derived_lineage"])
    if alternatives != snapshot["net_effect_bound"]:
        raise InvalidExpression("Retain the exact correlated family bound.")
    data = snapshot["graph"]
    graph = SharedPlacement(data["points"], [UpperBound(term["left"], term["right"], term["upper"],
        tuple(term["evidence"])) for term in data["constraints"]])

    def evaluate(region):
        from .wiki_rule_revisions import matches_rule_time
        terms = snapshot["definition"]["effective"]["terms"]
        applies = matches_rule_time([term for term in terms if term["kind"] != "relative"], snapshot["tick"])
        point = _point({"kind": "tick", "tick": snapshot["tick"]})
        if applies:
            applies = all(region.test(UpperBound(point, term["event"], -1, (term["event"],)))
                if term["order"] == "before" else region.test(UpperBound(term["event"], point, -1, (term["event"],)))
                for term in terms if term["kind"] == "relative")
        if not applies:
            return RegionalValue("absent", details={"applicability": "outside"})
        if base["outcome"]["value"]["kind"] == "unknown":
            return RegionalValue("undetermined", details={"applicability": "applies"})
        return RegionalValue("value",
            json.dumps(base["outcome"], sort_keys=True, separators=(",", ":")), details={"applicability": "applies"})

    resolution = evaluate_regions(graph, evaluate)
    applicability = {leaf.value.details["applicability"] for leaf in resolution.alternatives}
    result = deepcopy(base)
    result["applicability"] = next(iter(applicability)) if len(applicability) == 1 else "undetermined"
    if resolution.state == "value":
        result["outcome"] = json.loads(resolution.value_json)
    elif resolution.state == "absent":
        result.update(outcome=None, reasons=[], revisions=[snapshot["selected_revision"]])
    else:
        result["outcome"] = {"type": snapshot["definition"].get("result_domain", snapshot["definition"]["purpose"]),
            "value": {"kind": "unknown", "reason": "Conflicting permitted timing evidence." if resolution.state == "conflict"
                else "Missing taught lineage or relative applicability is unresolved."}}
        if resolution.state == "conflict":
            result["reasons"] = []
    code = "AUTHORITY_RELATIVE_GAP_" + resolution.state.upper()
    evidence = [ref for ref in snapshot["timing_evidence"] if ref["id"] in resolution.evidence]
    result["reasons"].append({"id": str(uuid5(NAMESPACE_URL, RELATIVE_GAP_PROFILE + code)), "code": code,
        "clause": snapshot["definition"]["expression"]["clause"],
        "actual": result["outcome"]["value"] if result["outcome"] else None, "expected": None,
        "evidence": evidence, "parents": []})
    regions = [{"conditions": [{"left": term.left, "right": term.right, "upper": term.upper,
        "evidence": list(term.evidence)} for term in leaf.conditions], "state": leaf.value.state,
        "value_json": leaf.value.value_json, "evidence": list(leaf.value.evidence), "details": leaf.value.details}
        for leaf in resolution.alternatives]
    return result, regions


def replay_relative_gap(snapshot):
    result, regions = _evaluate(snapshot)
    if snapshot.get("regions") != regions:
        raise InvalidExpression("Retain every captured applicability region.")
    return result


def capture_relative_gap(definition, bindings, tick, selected_revision, records, missing, by_revision, reader,
        derived_lineage, placement, timing_evidence):
    reads = {}

    class CapturingReader:
        def read(self, subject, field, qualifier):
            key = _read_key(subject, field, qualifier)
            if key not in reads:
                if len(reads) >= MAX_AUTHORITY_READS:
                    raise AuthorityProfileExceeded("The relative gap exceeds its 64-permitted-field profile.")
                reads[key] = deepcopy(reader.read(subject, field, qualifier))
            return deepcopy(reads[key])

    unused, net = missing_waiver_completion(definition, bindings, records, missing, by_revision, CapturingReader(),
        derived_lineage=derived_lineage)
    if not placement or len(placement) != 1 or placement[0]["query"] != {"kind": "tick", "tick": tick}:
        raise InvalidExpression("Use one captured actor placement for this exact question.")
    snapshot = deepcopy({"kind": "actor_authority_relative_gap", "version": 1, "profile": RELATIVE_GAP_PROFILE,
        "definition": definition, "bindings": bindings, "tick": tick, "selected_revision": selected_revision,
        "records": records, "missing": sorted(row["id"] for row in missing),
        "lesson_evidence": {identity: row["lessons"] for identity, row in by_revision.items()},
        "derived_lineage": derived_lineage, "reads": reads, "net_effect_bound": net,
        "prior_issuer_possibilities": PRIOR_ISSUER_POSSIBILITIES,
        "bound_semantics": "overapproximation_of_one_governing_waiver",
        "graph": placement[0]["graph"], "timing_evidence": timing_evidence})
    try:
        result, regions = _evaluate(snapshot)
    except TemporalProfileExceeded as error:
        raise AuthorityProfileExceeded(str(error)) from error
    snapshot["regions"] = regions
    return result, snapshot
