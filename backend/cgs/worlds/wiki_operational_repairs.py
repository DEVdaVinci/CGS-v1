"""Author-scoped provisional repair checks for independent operational findings."""

from decimal import Decimal, DecimalException, Inexact, localcontext
from fractions import Fraction
from functools import reduce
from itertools import islice
from math import ceil, floor
from uuid import uuid5

from django.db import connection, transaction
from django.db.models import Q

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiAssertion, WikiFinding, WikiObservation, WikiOperationalRepairApplication, WikiRuleEvaluation, WikiRuleRevision, WikiWorld
from .services import digest_json
from .wiki import at_tick, entry_for, reject, typed_value, wiki_access
from .wiki_expressions import UNITS, InvalidExpression, compare, evaluate_expression
from .wiki_fixed_temporal import capture_numeric_read, slot_has_history, world_has_history
from .wiki_operational_rules import field_type
from .wiki_repair_conditions import Interval, comparison_region, complement, intersection, normalize, rating_text
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_revisions import matches_rule_time
from .wiki_schema import FIELDS, MAX_CLOCK
from .wiki_work_budget import WorkBudget, charge_nodes, profile, retain_output, work_budget


MAX_CHECKS = 32
MAX_MEASUREMENTS = 64
DECIMAL_STEP = Decimal("0.000000001")
DECIMAL_MAX = Decimal("999999999999999.999999999")
_REVERSE = {"LT": "GT", "LE": "GE", "GE": "LE", "GT": "LT", "EQ": "EQ", "NE": "NE"}


def _quantity_type(row):
    field = FIELDS.get(row.field)
    if field is None or field.value_kind not in ("decimal", "integer"):
        return None
    qualifier = ("ref", row.qualifier.kind) if row.qualifier_id else None
    try:
        value_type = field_type(row.entry.kind, row.field, qualifier)
    except InvalidExpression:
        return None
    return value_type if value_type[0] == "quantity" else None


def _known_facts(check):
    if check.tick is None:
        return WikiAssertion.objects.none()
    evidence = {identity for read in check.dependencies for identity in read.get("evidence", [])}
    return at_tick(WikiAssertion.objects.filter(pk__in=evidence, entry__wiki=check.subject.wiki_id),
        check.tick).select_related("entry", "qualifier").order_by("field", "id")


def _fact_detail(fact, unit):
    from .wiki_repair_writes import ASSERTION_STATE, _state
    return {**_state(fact, ASSERTION_STATE), "entry": fact.entry.name,
        "label": FIELDS[fact.field].label, "value": str(fact.value), "unit": unit}


def _number(row, value):
    if FIELDS[row.field].value_kind == "integer":
        try:
            number = int(value)
        except ValueError:
            reject("INVALID_REPAIR_VALUE", "Choose a whole number for this input.")
        return typed_value(row.entry, row.field, number)
    return typed_value(row.entry, row.field, value)


def _domain(row):
    field = FIELDS[row.field]
    if field.value_kind == "integer":
        return Decimal(0), Decimal(MAX_CLOCK), Decimal(1)
    minimum = field.minimum if field.minimum is not None else (
        0 if row.field in ("mass_kg", "width_cm", "length_cm") else -DECIMAL_MAX)
    maximum = field.maximum if field.maximum is not None else DECIMAL_MAX
    return Decimal(minimum), Decimal(maximum), DECIMAL_STEP


def _contains_input(row, step):
    lower = Fraction(row.lower) / Fraction(step)
    upper = Fraction(row.upper) / Fraction(step)
    first = ceil(lower) if row.lower_closed else floor(lower) + 1
    last = floor(upper) if row.upper_closed else ceil(upper) - 1
    return first <= last


class RepairReads:
    """Use the recorded slot lookup and replace only an unambiguous selected fact."""

    def __init__(self, wiki, check, edits, domain, shared_history):
        self.wiki, self.check, self.edits = wiki, check, edits
        self.cache, self.used = {}, set()
        self.shared_history = shared_history
        self.domain = domain

    def bind(self, definition):
        self.bindings = {"subject": {"id": str(self.check.subject_id), "kind": definition["roles"]["subject"]}}

    def read(self, ref, field, qualifier, *, replacing=True):
        key = (ref["id"], field, qualifier["id"] if qualifier else None)
        if key not in self.cache:
            entry = entry_for(self.wiki, ref["id"])
            if self.shared_history and slot_has_history(self.wiki, entry, field, key[2], tick=self.check.tick):
                raise InvalidExpression("A candidate input requires its compatible temporal provider.")
            self.cache[key] = capture_numeric_read(entry, ref, field, qualifier, self.check.tick)
        values, evidence, dependency = self.cache[key]
        selected = self.edits.keys() & set(dependency["evidence"])
        if not replacing or not selected:
            return values, evidence, dependency
        if len(values) != 1 or values[0]["kind"] != "quantity" or len(dependency["evidence"]) != 1:
            raise InvalidExpression("An edited measurement has competing or unresolved source evidence.")
        identity = next(iter(selected))
        self.used.add(identity)
        return [{**values[0], "decimal": str(self.edits[identity])}], evidence, dependency


def _scale(unit):
    dimension, scale = UNITS.get(unit, (unit, Decimal(1)))
    return dimension, Fraction(scale)


def _exact_decimal(fraction):
    with localcontext() as context:
        context.prec = 50
        context.traps[Inexact] = True
        return Decimal(fraction.numerator) / Decimal(fraction.denominator)


def _safe_affine(unit, slope, offset, domain):
    lower, upper, step = map(Fraction, domain)
    try:
        # Check all intermediate values on the field's finite input grid. A
        # representable initial value and increment bound the scale of the
        # entire lattice, and the largest endpoints bound its precision.
        first, last = (_exact_decimal(slope * bound + offset) for bound in (lower, upper))
        increment = _exact_decimal(slope * step)
        scale = min(first.as_tuple().exponent, last.as_tuple().exponent, increment.as_tuple().exponent)
        magnitude = max(first.copy_abs(), last.copy_abs())
        if magnitude and (magnitude.adjusted() > 100 or magnitude.adjusted() - scale >= 50):
            return None
        return unit, slope, offset
    except DecimalException:
        return None


def _linear(node, reads, variable):
    """Return a*x + b in its evaluated unit or no proven exact inverse."""
    charge_nodes()
    if node["kind"] == "const" and node["value"]["kind"] == "quantity":
        value = node["value"]
        if value.get("unit_version"):
            return None
        return value["unit"], Fraction(0), Fraction(Decimal(value["decimal"]))
    if node["kind"] != "call":
        return None
    operator, operands = node["operator"], node["bindings"]
    if operator == "O02":
        def reference(operand):
            if operand["kind"] == "role":
                return reads.bindings.get(operand["name"])
            if operand["kind"] == "const" and operand["value"]["kind"] == "ref":
                return operand["value"]["ref"]
            return None
        subject = reference(operands["subject"])
        qualifier = reference(operands["qualifier"]) if "qualifier" in operands else None
        if subject is None or ("qualifier" in operands and qualifier is None):
            return None
        key = (subject, operands["field"]["value"]["value"], qualifier)
        values, _, dependency = reads.read(*key, replacing=False)
        if len(values) != 1 or values[0]["kind"] != "quantity" or values[0].get("unit_version"):
            return None
        unit = values[0]["unit"]
        if dependency["evidence"] == [variable]:
            return unit, Fraction(1), Fraction(0)
        if variable in dependency["evidence"]:
            return None
        edited, _, _ = reads.read(*key)
        return unit, Fraction(0), Fraction(Decimal(edited[0]["decimal"]))
    if operator not in ("O08", "O09", "O10", "O11", "O12"):
        return None
    parts = [_linear(child, reads, variable) for child in node["args"]]
    if not all(parts):
        return None
    unit, slope, offset = parts[0]
    if operator == "O08":
        if "unit_version" in operands:
            return None
        target = operands["unit"]["value"]["value"]
        ratio = _scale(unit)[1] / _scale(target)[1]
        return _safe_affine(target, slope * ratio, offset * ratio, reads.domain)
    other, change, fixed = parts[1]
    if operator in ("O09", "O10"):
        ratio = _scale(other)[1] / _scale(unit)[1]
        if not _safe_affine(unit, change * ratio, fixed * ratio, reads.domain):
            return None
        direction = ratio if operator == "O09" else -ratio
        return _safe_affine(unit, slope + change * direction, offset + fixed * direction, reads.domain)
    if other == "scalar" and not change:
        if operator == "O11":
            return _safe_affine(unit, slope * fixed, offset * fixed, reads.domain)
        if operator == "O12" and fixed:
            return _safe_affine(unit, slope / fixed, offset / fixed, reads.domain)
    return None


def _region(node, reads, variable):
    charge_nodes()
    if node["kind"] == "const" and node["value"]["kind"] == "boolean":
        return [Interval()] if node["value"]["value"] else []
    if node["kind"] != "call":
        return None
    op, args = node["operator"], node["args"]
    if op in ("O04", "O05", "O06"):
        parts = [_region(child, reads, variable) for child in args]
        if any(part is None for part in parts):
            return None
        if op == "O06":
            return complement(parts[0])
        if op == "O04":
            return reduce(intersection, parts, [Interval()])
        return normalize([row for part in parts for row in part])
    if not op.startswith("O03."):
        return None
    left, right = [_linear(argument, reads, variable) for argument in args]
    if not left or not right or _scale(left[0])[0] != _scale(right[0])[0]:
        return None
    relation = op[4:]
    ratio = _scale(right[0])[1] / _scale(left[0])[1]
    if not _safe_affine(left[0], right[1] * ratio, right[2] * ratio, reads.domain):
        return None
    slope, target = left[1] - right[1] * ratio, right[2] * ratio - left[2]
    if not slope:
        return [Interval()] if compare(relation, -target, 0) else []
    boundary = target / slope
    try:
        endpoint = _exact_decimal(boundary)
    except DecimalException:
        return None
    return comparison_region(relation if slope > 0 else _REVERSE[relation], endpoint)


def _checked_rows(base, facts, source):
    fields = [str(fact.pk) for fact in facts]
    affected = Q(pk=base.pk)
    for identity in fields:
        affected |= Q(dependencies__contains=[{"evidence": [identity]}])
    scoped = WikiRuleEvaluation.objects.filter(subject__wiki_id=base.subject.wiki_id,
        revision__definition__purpose__in=("compliance", "feasibility"))
    latest = scoped.filter(source_edit__lte=source).order_by(
        "check_id", "-source_edit").distinct("check_id").values("pk")
    return scoped.filter(affected, pk__in=latest).select_related("revision__family__entry", "subject").order_by("source_edit", "id")


def _repair_facts(wiki, base, selected):
    facts, reviewed, expanded = {}, set(), set()

    def collect(check):
        reviewed.add(check.pk)
        for row in _known_facts(check).iterator(chunk_size=16):
            if _quantity_type(row):
                facts.setdefault(str(row.pk), row)
            if len(facts) >= MAX_MEASUREMENTS:
                break

    collect(base)
    frontier = set(facts)
    # An extra input must be recorded on a check connected to the original
    # finding or an already selected follow-up. Keep unselected paths sparse.
    while frontier and len(reviewed) < MAX_CHECKS and len(facts) < MAX_MEASUREMENTS:
        expanded.update(frontier)
        checks = _checked_rows(base, [facts[identity] for identity in frontier], wiki.edit_counter).exclude(pk__in=reviewed)
        for check in checks[:MAX_CHECKS - len(reviewed)]:
            collect(check)
            if len(facts) >= MAX_MEASUREMENTS:
                break
        frontier = (selected & facts.keys()) - expanded
    return facts, len(facts) >= MAX_MEASUREMENTS or len(reviewed) >= MAX_CHECKS


def preview_operational_repair(world_id, account_id, evaluation_id, expected_edit, edits, variable=None):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        _require_repair_schema()
        wiki = WikiWorld.objects.filter(pk=world_id).first()
        if wiki is None:
            raise resource_unavailable()
        if wiki.edit_counter != expected_edit:
            raise CgsError(409, "STALE_OPERATIONAL_REPAIR", "Reopen the current finding before reviewing a repair.")
        with work_budget(WorkBudget(profile())):
            base, facts, proposed, value = _plan(wiki, evaluation_id, edits, variable)
            value["plan"] = _plan_digest(base, proposed, value)
            retain_output(value)
            return value


def _plan(wiki, evaluation_id, edits, variable=None):
    from .wiki_operational_rules import check_status, describe_check

    base = WikiRuleEvaluation.objects.select_related("subject", "revision__family__entry").filter(
        pk=evaluation_id, subject__wiki=wiki, revision__family__entry__wiki=wiki, tick__isnull=False,
        source_edit__lte=wiki.edit_counter).first()
    if base is None:
        raise resource_unavailable()
    if WikiRuleEvaluation.objects.filter(check_id=base.check_id,
            source_edit__gt=base.source_edit, source_edit__lte=wiki.edit_counter).exists():
        raise CgsError(409, "STALE_OPERATIONAL_REPAIR", "Reopen the current finding before reviewing a repair.")
    if base.revision.definition["purpose"] not in ("compliance", "feasibility") or check_status(base.result) not in ("failed", "unresolved"):
        reject("INVALID_OPERATIONAL_REPAIR", "Choose a current failed or unresolved constraint finding.")
    variable = str(variable) if variable else None
    requested = {str(edit["assertion_id"]) for edit in edits} | ({variable} if variable else set())
    facts, limited = _repair_facts(wiki, base, requested)
    options = [_fact_detail(row, _quantity_type(row)[1]) for row in facts.values()]
    proposed = {}
    for edit in edits:
        identity = str(edit["assertion_id"])
        if identity not in facts or identity in proposed:
            reject("INVALID_REPAIR_INPUT", "Choose distinct captured measurements from this finding.")
        proposed[identity] = _number(facts[identity], edit["value"])
    if variable is not None and variable not in facts:
        reject("INVALID_REPAIR_INPUT", "Choose a captured measurement to vary.")
    selected = proposed.keys() | ({variable} if variable else set())
    domain = _domain(facts[variable]) if variable else None
    region = [Interval(domain[0], domain[1], True, True)] if domain else None
    checks, unchecked, consumed = [], [], set()
    shared_history = world_has_history(wiki)
    related = [facts[identity] for identity in selected]
    for index, (check, scopes) in enumerate(islice(_candidate_checks(wiki, base, related), MAX_CHECKS + 1)):
        if index == MAX_CHECKS:
            unchecked.append("More related checks remain outside the preview limit.")
            break
        detail, exact, used = _check_candidate(wiki, check, scopes, proposed, variable if region is not None else None,
            domain, shared_history, require_applies=check.pk == base.pk)
        if detail["id"] is not None or detail["status"] != "outside":
            checks.append(detail)
        consumed.update(used)
        if detail.get("unchecked"):
            unchecked.append(detail["unchecked"])
        if region is not None:
            region = intersection(region, exact) if exact is not None else None
    if proposed.keys() - consumed:
        unchecked.append("At least one proposed measurement was not read by the forward checks.")
    observations, unbounded_observations = _observation_changes(facts, proposed)
    if unbounded_observations:
        unchecked.append("More affected observations remain outside the preview limit.")
    if unchecked:
        region = None
    intervals = None if region is None else [
        {"lower": rating_text(row.lower), "lower_inclusive": row.lower_closed,
            "upper": rating_text(row.upper), "upper_inclusive": row.upper_closed}
        for row in region if _contains_input(row, domain[2])]
    value = {"kind": "operational_repair_preview", "version": 1, "source_edit": wiki.edit_counter,
        "base_finding": describe_check(base), "measurements": options, "checks": checks, "unchecked": unchecked,
        "more_measurements": limited,
        "changed_measurements": sum(facts[identity].value != number for identity, number in proposed.items()),
        "preserved_observations": observations,
        "variable": variable, "step": rating_text(domain[2]) if domain else None, "intervals": intervals,
        "range_status": "not_requested" if not variable else "unsupported" if intervals is None else "conditional"}
    return base, facts, proposed, value


def _observation_changes(facts, proposed):
    query = Q(pk__in=[])
    for identity, value in proposed.items():
        if value != facts[identity].value:
            query |= Q(assertion_id=identity) & ~Q(value=value)
    observations = list(WikiObservation.objects.filter(query).order_by("pk").values("pk", "assertion_id", "learned_at")[:MAX_MEASUREMENTS + 1])
    return [{"id": str(row["pk"]), "assertion_id": str(row["assertion_id"]), "learned_at": row["learned_at"]}
        for row in observations[:MAX_MEASUREMENTS]], len(observations) > MAX_MEASUREMENTS


def _candidate_checks(wiki, base, affected):
    from .wiki_direct_discovery import direct_contexts
    seen = set()
    for check in _checked_rows(base, affected, wiki.edit_counter).iterator(chunk_size=MAX_CHECKS + 1):
        seen.add(check.check_id)
        scopes = None
        if check.snapshots and check.snapshots[0].get("kind") == "direct_rule_scope":
            identities = check.snapshots[0]["scope_revisions"]
            scopes = tuple(WikiRuleRevision.objects.filter(pk__in=identities, family__entry__wiki=wiki).order_by("pk"))
            if len(scopes) != len(identities):
                raise CgsError(409, "STALE_OPERATIONAL_REPAIR", "Reopen the rule's current direct scope before reviewing a repair.")
        yield check, scopes
    changes = {(row.entry_id, row.field) for row in affected}
    for context in direct_contexts(wiki, {"op": "apply_operational_repair"}, changes, {}, source_edit=wiki.edit_counter):
        identity = uuid5(wiki.pk, "direct-rule:" + context.key)
        if identity in seen:
            continue
        if context.previous is not None:
            yield context.previous, context.scopes
        else:
            # This is a prospective check addressed by its stable identity.
            # It receives an evaluation ID only after successful publication.
            check = WikiRuleEvaluation(id=None, check_id=identity, revision=context.rule, subject=context.subject, tick=context.tick)
            yield check, context.scopes


def _check_candidate(wiki, check, scopes, proposed, variable, domain, shared_history, *, require_applies):
    from .wiki_operational_rules import check_status
    detail = {"id": str(check.pk) if check.pk else None, "check_id": str(check.check_id), "revision_id": str(check.revision_id),
        "entry_id": str(check.revision.family.entry_id), "subject_id": str(check.subject_id),
        "tick": check.tick, "source": check.revision.definition["source"],
        "prior_status": check_status(check.result) if check.pk else None}
    definition = check.revision.definition
    try:
        if (definition["registry"] != RATING_REGISTRY_V1 or check.occurrence_id or check.tick is None
                or check.snapshots and check.snapshots[0].get("kind") == "canonical_temporal_expression_snapshot"):
            raise InvalidExpression("This check requires its compatible temporal or authority provider.")
        if not matches_rule_time(definition["effective"]["terms"], check.tick):
            return {**detail, "status": "outside", "reasons": []}, [Interval()], set()
        reads = RepairReads(wiki, check, proposed, domain, shared_history)
        status, scope_region, reasons = _direct_scope(scopes, reads, variable, detail)
        reads.bind(definition)
        if status == "passed":
            value, details, _ = evaluate_expression(definition["expression"], reads.bindings, reads.read)
            status = _boolean_status(value)
            reasons.extend(details)
    except InvalidExpression as error:
        return {**detail, "status": "unchecked", "reasons": [], "unchecked": str(error)}, None, set()
    detail.update(status=status, reasons=reasons[:100])
    if len(reasons) > 100:
        detail["unchecked"] = "Additional reasons for a related check are outside this preview page."
    used = set(reads.used)
    try:
        exact = _region(definition["expression"], reads, variable) if variable and scope_region is not None else None
        if exact is not None and scopes is not None:
            exact = intersection(scope_region, exact) if require_applies else normalize([*complement(scope_region), *exact])
    except InvalidExpression:
        exact = None
    return detail, exact, used


def _boolean_status(value):
    if value["kind"] == "boolean":
        return "passed" if value["value"] else "failed"
    return "unresolved"


def _direct_scope(scopes, reads, variable, detail):
    if scopes is None:
        return "passed", [Interval()], []
    regions, statuses, reasons, sources = [], [], [], {row["id"]: row for row in detail["source"]}
    for scope in scopes:
        definition = scope.definition
        sources.update((row["id"], row) for row in definition["source"])
        reads.bind(definition)
        expression = definition["expression"]["args"][0]
        value, explanation, _ = evaluate_expression(expression, reads.bindings, reads.read)
        statuses.append(_boolean_status(value))
        reasons.extend({**row, "id": str(uuid5(scope.pk, row["id"]))} for row in explanation)
        if variable:
            regions.append(_region(expression, reads, variable))
    detail["source"] = list(sources.values())
    status = "passed" if "passed" in statuses else "unresolved" if "unresolved" in statuses else "outside"
    exact = None if any(region is None for region in regions) else normalize([row for region in regions for row in region])
    return status, exact, reasons


def _plan_digest(base, proposed, value):
    if (not proposed or (value["variable"] and value["variable"] not in proposed)
            or value["unchecked"] or any(row["status"] not in ("passed", "outside") for row in value["checks"])
            or not any(row["id"] == str(base.pk) and row["status"] == "passed" for row in value["checks"])
            or not value["changed_measurements"]):
        return None
    # Bind the reviewed forward candidate independently of the optional inverse.
    return digest_json({"source_edit": value["source_edit"], "base": str(base.pk), "edits": proposed,
        "checks": value["checks"], "preserved_observations": value["preserved_observations"]})


def apply_operational_repair(wiki, command):
    from .wiki_writes import _correct_fact

    _require_repair_schema()
    base, facts, proposed, preview = _plan(wiki, command["base_evaluation"], command["measurements"])
    if _plan_digest(base, proposed, preview) != command["plan"]:
        reject("OPERATIONAL_REPAIR_REVIEW_REQUIRED", "Preview this exact candidate and resolve the related checks before applying it.")
    observations = preview["preserved_observations"]
    if observations and not command["acknowledge_observation_findings"]:
        reject("OPERATIONAL_REPAIR_OBSERVATIONS_REQUIRE_REVIEW", "Confirm that earlier observations should retain their values with a source-changed finding.")
    source = entry_for(wiki, command["source_id"], "source")
    affected, changes = set(), []
    for identity, value in proposed.items():
        row = facts[identity]
        if row.value == value:
            continue
        _, fields = _correct_fact(wiki, {"assertion_id": identity, "value": value,
            "citation_id": source.pk, "source": "Reviewed operational measurement correction"})
        affected.update(fields)
        changes.append({"before": _fact_detail(row, _quantity_type(row)[1]), "value": str(value)})
    checked = [{key: row[key] for key in ("id", "check_id", "status", "subject_id", "entry_id", "tick")} for row in preview["checks"]]
    application = WikiOperationalRepairApplication.objects.create(base_evaluation=base, source=source,
        source_edit=wiki.edit_counter + 1, evidence={"version": 1, "measurements": changes, "checked": checked,
            "preserved_observations": observations})
    return application.pk, affected


def finalize_operational_repair(wiki, identity):
    from .wiki_operational_rules import check_status

    application = WikiOperationalRepairApplication.objects.select_related("base_evaluation").get(pk=identity)
    checks = application.evidence["checked"]
    existing = WikiRuleEvaluation.objects.filter(subject__wiki=wiki, check_id__in=[row["check_id"] for row in checks],
        source_edit__lte=application.source_edit).order_by("check_id", "-source_edit").distinct("check_id")
    current = {str(row.check_id): row for row in existing}
    for checked in checks:
        result = current.get(checked["check_id"])
        if result is None or check_status(result.result) != checked["status"]:
            reject("OPERATIONAL_REPAIR_OUTCOME_CHANGED", "The saved checks differ from the reviewed candidate. Reopen the findings and review again.")
        checked["result_id"] = str(result.pk)
        if checked["id"] == str(application.base_evaluation_id):
            application.successor_evaluation = result
    application.save(update_fields=["evidence", "successor_evaluation"])
    return set(WikiFinding.objects.filter(entry__wiki=wiki, code="OBSERVATION_SOURCE_CHANGED",
        key__in=["evidence:" + row["id"] for row in application.evidence["preserved_observations"]]).values_list("pk", flat=True))


def read_operational_repair(world_id, account_id, evaluation_id):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        _require_repair_schema()
        if not WikiRuleEvaluation.objects.filter(pk=evaluation_id, subject__wiki_id=world_id,
                revision__family__entry__wiki_id=world_id).exists():
            raise resource_unavailable()
        application = WikiOperationalRepairApplication.objects.filter(
            Q(base_evaluation_id=evaluation_id) | Q(successor_evaluation_id=evaluation_id),
            base_evaluation__subject__wiki_id=world_id, receipt__isnull=False).order_by("-source_edit").first()
        if application is None:
            return {"kind": "operational_repair_history", "version": 1, "application": None}
        return {"kind": "operational_repair_history", "version": 1, "application": {
            "id": str(application.pk), "source_id": str(application.source_id), "receipt_id": str(application.receipt_id),
            "base_evaluation_id": str(application.base_evaluation_id), "successor_evaluation_id": str(application.successor_evaluation_id),
            "source_edit": application.source_edit, **application.evidence}}


def _require_repair_schema():
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s)", [WikiOperationalRepairApplication._meta.db_table])
        if cursor.fetchone()[0] is None:
            raise CgsError(426, "OPERATIONAL_REPAIR_READER_REQUIRED", "Upgrade the operational repair schema before using this workflow.")
