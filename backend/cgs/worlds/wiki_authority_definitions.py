"""Explicit scoped instruments under a separate, versioned operator registry."""
from decimal import Decimal

from cgs.api import resource_unavailable
from .models import WikiEvent, WikiRuleFamily, WikiRuleRevision
from .wiki import entry_for, reject
from .wiki_expressions import InvalidExpression, validate_expression
from .wiki_rule_revisions import _rule_bounds
from .wiki_schema import ACTORS, ENTITY_KINDS, MAX_CLOCK
from .wiki_authority_profiles import (AUTHORITY_PROFILE, AUTHORITY_TEMPORAL_PROFILE, AUTHORITY_INTENT_PROFILE,
    AUTHORITY_ADOPTION_PROFILE, AUTHORITY_ENACTMENT_PROFILE, AUTHORITY_SELECTION_PROFILE, shared_authority_capture)


AUTHORITY_REGISTRY = "00000000-0000-4000-8000-000000000021"
PARTIES = (*ACTORS, "group")
COMMON = {"issuer", "jurisdiction", "operation"}
TARGET = {"target", "clause", "issued_at"}
MODIFIER_PERMISSIONS = {"O14.waiver": "waive", "O14.replacement": "replace", "O14.priority": "priority"}
CLASS_SCOPE_FIELDS = ("character_class", "extra_class")
LAW_ADOPTION = {"enacted_by", "adoption_authority", "adoption_target", "adopted_at", "adoption_policy"}


def atom(node, kind):
    if node.get("kind") != "const" or node.get("value", {}).get("kind") != kind:
        raise InvalidExpression("Instrument metadata requires explicitly typed constants.")
    return node["value"]


def literal_ref(node, kind=None):
    value = atom(node, "ref")["ref"]
    if kind is not None and value["kind"] != kind:
        raise InvalidExpression("Choose a reference with the instrument's declared kind.")
    return value


def literal_text(node):
    return atom(node, "text")["value"]


def class_scope(definition):
    if definition.get("format_version") == 6:
        bindings = definition["expression"]["bindings"]
        if "scope_class" in bindings:
            return literal_text(bindings["scope_field"]), literal_ref(bindings["scope_class"], "class")
    return None


def issued_tick(node):
    if node.get("kind") == "const" and node.get("value", {}).get("kind") == "ref":
        return {"kind": "occurrence", "id": literal_ref(node, "occurrence")["id"]}
    value = atom(node, "quantity")
    number = Decimal(value["decimal"])
    if value["unit"] != "tick" or not number.is_finite() or number != number.to_integral_value() or not 0 <= number <= MAX_CLOCK:
        raise InvalidExpression("Declare an exact issuance tick within the Wiki clock.")
    return int(number)


def nodes(expression):
    pending = [expression]
    while pending:
        node = pending.pop()
        yield node
        if node["kind"] == "call":
            pending.extend((*node["args"], *node["bindings"].values()))


def clause_node(definition, identity):
    matches = [node for node in nodes(definition["expression"]) if node.get("clause") == identity]
    if len(matches) != 1:
        raise InvalidExpression("The instrument must target one stable clause in its pinned revision.")
    return matches[0]


def requirement_type(node, visit):
    if node.get("operator") != "O14.requirement":
        return None
    if (len(node["args"]) != 1 or not {"when_waived"} <= node["bindings"].keys()
            or node["bindings"].keys() - {"when_waived", "when_displaced"}
            or visit(node["args"][0]) != ("boolean", None)):
        raise InvalidExpression("A requirement declares one predicate and its explicit waiver disposition.")
    atom(node["bindings"]["when_waived"], "boolean")
    if "when_displaced" in node["bindings"]:
        atom(node["bindings"]["when_displaced"], "boolean")
    return "boolean", None


def _entry_reference(wiki, node, *, party=False):
    from .wiki_operational_rules import entry_kinds
    reference = literal_ref(node)
    entry = entry_for(wiki, reference["id"])
    if entry.kind not in entry_kinds(reference["kind"]) or party and entry.kind not in PARTIES:
        raise resource_unavailable()
    return entry


def _validate_law_adoption(wiki, definition, bindings):
    target = literal_ref(bindings["adoption_target"], "definition_revision")["id"]
    revision = WikiRuleRevision.objects.filter(pk=target, family_id=definition["family"], family__entry__wiki=wiki).first()
    if revision is None:
        raise resource_unavailable()
    earlier = revision.definition["expression"]["bindings"]
    if (revision.definition.get("format_version") != 6 or class_scope(revision.definition) != class_scope(definition)
            or revision.definition["roles"] != definition["roles"]
            or any(earlier[key] != bindings[key] for key in ("jurisdiction", "operation"))):
        raise InvalidExpression("Name an earlier governing revision with the same declared adoption scope.")
    _entry_reference(wiki, bindings["enacted_by"], party=True)
    family = literal_ref(bindings["adoption_authority"], "definition_family")["id"]
    if not WikiRuleFamily.objects.filter(pk=family, entry__wiki=wiki, revisions__definition__registry=AUTHORITY_REGISTRY,
            revisions__definition__purpose="instrument").exists():
        raise resource_unavailable()
    issued = issued_tick(bindings["adopted_at"])
    if isinstance(issued, dict) and not WikiEvent.objects.filter(pk=issued["id"], wiki=wiki).exclude(node_kind="group").exists():
        raise resource_unavailable()
    if literal_text(bindings["adoption_policy"]) not in ("issuance", "continuing"):
        raise InvalidExpression("Choose authority at adoption or through the effective use of the law.")


def validate_authority_definition(wiki, definition):
    """Validate structure and scope; a stored claim is not its own authority."""
    from .wiki_operational_rules import field_type
    if (definition["registry"] != AUTHORITY_REGISTRY or definition.get("stages") or "outputs" in definition
            or len(definition["roles"]) != 1 or not set(definition["roles"]) <= {"subject", "holder"}
            or next(iter(definition["roles"].values())) not in (*ENTITY_KINDS, "character")):
        reject("INVALID_AUTHORITY_DEFINITION", "Declare one typed subject and the scoped-authority registry.")
    try:
        terms = definition["effective"].get("terms", [])
        if (definition["effective"]["kind"] != "constraints" or not terms
                or any(term["kind"] not in ("exact", "lower", "upper", "relative") for term in terms)
                or _rule_bounds([term for term in terms if term["kind"] != "relative"])[0] > _rule_bounds([term for term in terms if term["kind"] != "relative"])[1]):
            raise InvalidExpression("Declare nonempty effective bounds for this instrument or question.")
        for term in terms:
            if term["kind"] == "relative" and not WikiEvent.objects.filter(pk=term["event"], wiki=wiki).exclude(node_kind="group").exists():
                raise resource_unavailable()
        if not definition["source"]:
            raise InvalidExpression("Choose explicit source evidence for the question or instrument.")
        for source in definition["source"]:
            if source["kind"] != "source":
                raise InvalidExpression("Instrument provenance requires Source records.")
            entry_for(wiki, source["id"], "source")
        node = definition["expression"]
        if node.get("kind") != "call":
            raise InvalidExpression("Choose the declared governing or instrument operation.")
        operator, bindings = node["operator"], node["bindings"]
        common = COMMON
        scope_keys = set()
        if definition.get("format_version") == 6:
            if operator != "O14.governed":
                raise InvalidExpression("Use the world-law format on a governing question.")
            if "governing_basis" in bindings:
                if literal_text(bindings["governing_basis"]) != "world_law":
                    raise InvalidExpression("Choose a sourced world law or explicitly name its issuer.")
                common = (COMMON - {"issuer"}) | {"governing_basis"}
            scope_keys = bindings.keys() & {"scope_field", "scope_class"}
            if scope_keys:
                if scope_keys != {"scope_field", "scope_class"}:
                    raise InvalidExpression("Name the Class and the relationship used to identify its members.")
                field, unused = class_scope(definition)
                if field not in CLASS_SCOPE_FIELDS:
                    raise InvalidExpression("Choose a primary or additional Class relationship.")
                role_kind = next(iter(definition["roles"].values()))
                if field_type(role_kind, field, None, link=True) != ("ref", "class"):
                    raise InvalidExpression("The declared subject must support this Class relationship.")
                _entry_reference(wiki, bindings["scope_class"])
            if "issuer" in common and not scope_keys:
                raise InvalidExpression("Choose impersonal world law or declare explicit Class scope.")
            adoption_keys = LAW_ADOPTION & bindings.keys()
            if adoption_keys:
                if adoption_keys != LAW_ADOPTION or definition["revision_intent"]["kind"] == "initial":
                    raise InvalidExpression("Declare the complete independent adoption of an earlier governing revision.")
                _validate_law_adoption(wiki, definition, bindings)
                common = common | LAW_ADOPTION
            elif definition["revision_intent"]["kind"] == "amendment":
                raise InvalidExpression("Declare the independent authority, adoption time and targeted earlier governing revision.")
        if definition.get("format_version") == 4:
            if operator not in MODIFIER_PERMISSIONS:
                raise InvalidExpression("Explicit enactment scope belongs to a modifying instrument.")
            enactment = definition["enactment"]
            if enactment["kind"] == "exact_scope":
                if set(enactment["bindings"]) != set(definition["roles"]):
                    raise InvalidExpression("Bind every declared beneficiary role explicitly for this scoped reissue.")
                for role, reference in enactment["bindings"].items():
                    if reference["kind"] != definition["roles"][role]:
                        raise InvalidExpression("The enactment beneficiary must have the declared role type.")
                    _entry_reference(wiki, {"kind": "const", "value": {"kind": "ref", "ref": reference}})
        if not common <= bindings.keys():
            raise InvalidExpression("Declare issuer, jurisdiction and operation explicitly." if "issuer" in common else
                "Declare the governing law, jurisdiction and operation explicitly.")
        if "issuer" in common:
            _entry_reference(wiki, bindings["issuer"], party=True)
        _entry_reference(wiki, bindings["jurisdiction"])
        if not literal_text(bindings["operation"]).strip():
            raise InvalidExpression("Name the particular operation this instrument covers.")
        if operator == "O14.governed":
            qualification = definition["purpose"] in ("acquisition", "retention")
            if qualification:
                entry_for(wiki, definition["entry"], "ability")
            if (definition["purpose"] not in ("compliance", "feasibility", "decision", "acquisition", "retention")
                    or definition.get("result_domain") != ("eligibility" if qualification else definition["purpose"])
                    or (qualification and definition["roles"] != {"holder": "character"})
                    or (not qualification and set(definition["roles"]) != {"subject"})
                    or set(bindings) not in (common | scope_keys, common | scope_keys | {"occurrence"})
                    or len(node["args"]) != 1):
                raise InvalidExpression("A governed question wraps one typed predicate and its declared scope.")
            if "occurrence" in bindings:
                occurrence = literal_ref(bindings["occurrence"], "occurrence")
                if not WikiEvent.objects.filter(pk=occurrence["id"], wiki=wiki).exclude(node_kind="group").exists():
                    raise resource_unavailable()
        else:
            expected_args = 2 if operator == "O14.replacement" else 1
            if definition["purpose"] != "instrument" or not TARGET <= bindings.keys() or len(node["args"]) != expected_args:
                raise InvalidExpression("Declare the instrument, target clause, issuance and beneficiary predicate.")
            issuance = issued_tick(bindings["issued_at"])
            if isinstance(issuance, dict) and not WikiEvent.objects.filter(pk=issuance["id"], wiki=wiki).exclude(node_kind="group").exists():
                raise resource_unavailable()
            target = literal_ref(bindings["target"], "definition_revision")
            revision = WikiRuleRevision.objects.filter(pk=target["id"], family__entry__wiki=wiki).first()
            if revision is None:
                raise resource_unavailable()
            target_node = clause_node(revision.definition, literal_ref(bindings["clause"], "clause")["id"])
            permission = literal_text(bindings["permission"]) if operator in ("O14.root", "O14.delegation") and "permission" in bindings else None
            if permission == "enact":
                if (revision.definition.get("format_version") != 6 or target_node != revision.definition["expression"]
                        or target_node["operator"] != "O14.governed"):
                    raise InvalidExpression("A lawmaking power targets the whole earlier governing revision.")
                if any(value.get("kind") == "role" for value in nodes(node["args"][0])):
                    raise InvalidExpression("Support lawmaking authority independently of the evaluated subject's identity.")
            elif target_node["operator"] not in ("O14.requirement", *MODIFIER_PERMISSIONS):
                raise InvalidExpression("Target a declared requirement or a waiver with its compatible displacement handler.")
            if target_node["operator"] == "O14.requirement" and revision.definition["expression"]["operator"] != "O14.governed":
                raise InvalidExpression("Issuing and beneficiary predicates cannot establish their own modifying authority.")
            if operator in ("O14.root", "O14.delegation"):
                allowed = COMMON | TARGET | {"recipient", "permission", "can_delegate"}
                if operator == "O14.delegation":
                    allowed |= {"authority", "chain_policy"}
                if set(bindings) - allowed or not {"recipient", "permission"} <= bindings.keys():
                    raise InvalidExpression("An explicit world root names its recipient and permitted instrument.")
                if definition.get("result_domain") != "issuing_authority":
                    raise InvalidExpression("An issuing instrument has the issuing-authority result domain.")
                _entry_reference(wiki, bindings["recipient"], party=True)
                if permission not in ("waive", "replace", "priority", "enact"):
                    raise InvalidExpression("Choose the specific issuing power conferred by this world root.")
                if "can_delegate" in bindings:
                    atom(bindings["can_delegate"], "boolean")
            elif operator in MODIFIER_PERMISSIONS:
                allowed = COMMON | TARGET | {"authority", "chain_policy"}
                if operator == "O14.priority":
                    allowed |= {"preferred", "preferred_clause"}
                if set(bindings) != allowed:
                    raise InvalidExpression("Name the independent issuing chain and all declared modifier operands.")
                if definition.get("result_domain") != operator.split(".")[1]:
                    raise InvalidExpression("The modifier declares its own legal-effect kind.")
                if operator == "O14.replacement" and target_node["operator"] != "O14.requirement":
                    raise InvalidExpression("This replacement handler requires a declared requirement condition.")
                if operator == "O14.priority":
                    if target_node["operator"] == "O14.requirement" and "when_displaced" not in target_node["bindings"]:
                        raise InvalidExpression("Declare what the combined question counts when this requirement is displaced.")
                    preferred = literal_ref(bindings["preferred"], "definition_revision")
                    preferred_revision = WikiRuleRevision.objects.filter(pk=preferred["id"], family__entry__wiki=wiki).first()
                    if preferred_revision is None:
                        raise resource_unavailable()
                    preferred_node = clause_node(preferred_revision.definition, literal_ref(bindings["preferred_clause"], "clause")["id"])
                    if preferred_node["operator"] not in ("O14.requirement", *MODIFIER_PERMISSIONS):
                        raise InvalidExpression("Prefer a declared governing requirement or modifier.")
            else:
                raise InvalidExpression("This authority registry has no compatible instrument handler yet.")
            if operator in (*MODIFIER_PERMISSIONS, "O14.delegation"):
                if not {"authority", "chain_policy"} <= bindings.keys():
                    raise InvalidExpression("Declare the independent issuing chain and continuation policy.")
                family = literal_ref(bindings["authority"], "definition_family")
                if family["id"] != definition["family"] and not WikiRuleFamily.objects.filter(pk=family["id"], entry__wiki=wiki,
                        revisions__definition__registry=AUTHORITY_REGISTRY,
                        revisions__definition__purpose="instrument").exists():
                    raise resource_unavailable()
                if literal_text(bindings["chain_policy"]) not in ("continuing", "issuance"):
                    raise InvalidExpression("Choose continuing authority or authority valid at issuance.")
        predicate = node["args"][0]
        if validate_expression(predicate, field_type, definition["roles"],
                special_type=requirement_type if operator == "O14.governed" else None) != ("boolean", None):
            raise InvalidExpression("The question or beneficiary scope must be a typed predicate.")
        if operator == "O14.replacement" and validate_expression(node["args"][1], field_type, definition["roles"]) != ("boolean", None):
            raise InvalidExpression("A replacement condition must be a typed predicate.")
        clauses = [value["clause"] for value in nodes(node) if value["kind"] == "call"]
        if len(set(clauses)) != len(clauses):
            raise InvalidExpression("Give each clause a distinct stable identity.")
        for predicate in node["args"]:
            for value in nodes(predicate):
                if value["kind"] == "const" and value["value"]["kind"] == "ref":
                    _entry_reference(wiki, value)
    except (InvalidExpression, KeyError, TypeError, ValueError) as error:
        reject("INVALID_AUTHORITY_DEFINITION", str(error))
