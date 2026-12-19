import json
from functools import cache
from pathlib import Path

from jsonschema import Draft202012Validator


@cache
def rule_validator(message):
    path = Path(__file__).resolve().parents[3] / "docs/ed-01/integration-v1.schema.json"
    definitions = json.loads(path.read_text(encoding="utf-8"))["$defs"]
    return Draft202012Validator({"$ref": f"#/$defs/{message}", "$defs": definitions})


@cache
def actor_validator(message):
    directory = Path(__file__).resolve().parents[3] / "docs/ed-01"
    definitions = json.loads((directory / "integration-v1.schema.json").read_text(encoding="utf-8"))["$defs"]
    actor = json.loads((directory / "actor-preview-v2.schema.json").read_text(encoding="utf-8"))["$defs"]
    def local(value):
        if isinstance(value, dict):
            return {key: item.replace("integration-v1.schema.json#/$defs/", "#/$defs/") if key == "$ref" else local(item) for key, item in value.items()}
        return [local(item) for item in value] if isinstance(value, list) else value
    return Draft202012Validator({"$ref": f"#/$defs/{message}", "$defs": {**definitions, **local(actor)}})


def within_rule_shape_limits(request):
    pending = [(request, 0)]
    count = 0
    while pending:
        item, depth = pending.pop()
        count += 1
        if depth > 32 or count + len(pending) > 16_384:
            return False
        if isinstance(item, dict):
            pending.extend((value, depth + 1) for value in item.values())
        elif isinstance(item, list):
            pending.extend((value, depth + 1) for value in item)
    return True


def has_duplicate_rule_clause(definition):
    """Clause identity belongs to one typed expression tree."""
    from .wiki_mechanisms import nodes, roots

    for root in roots(definition):
        seen = set()
        for node in nodes(root):
            clause = node.get("clause")
            if clause is None:
                continue
            if clause in seen:
                return True
            seen.add(clause)
    return False


@cache
def retention_repair_validator(message, version=1):
    directory = Path(__file__).resolve().parents[3] / "docs/ed-01"
    definitions = json.loads((directory / "integration-v1.schema.json").read_text(encoding="utf-8"))["$defs"]
    retained = json.loads((directory / "retention-repair-v1.schema.json").read_text(encoding="utf-8"))["$defs"]
    if version == 2:
        retained = {**retained, **json.loads((directory / "retention-repair-v2.schema.json").read_text(encoding="utf-8"))["$defs"]}
    elif version != 1:
        raise ValueError("Use a supported retention repair version.")
    def local(value):
        if isinstance(value, dict):
            return {key: item.replace("integration-v1.schema.json#/$defs/", "#/$defs/").replace("retention-repair-v1.schema.json#/$defs/", "#/$defs/") if key == "$ref" else local(item)
                for key, item in value.items()}
        return [local(item) for item in value] if isinstance(value, list) else value
    return Draft202012Validator({"$ref": f"#/$defs/{message}", "$defs": {**definitions, **local(retained)}})
