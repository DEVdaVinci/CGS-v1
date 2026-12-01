"""Compatibility entry points for typed, zero-spend activation proposals."""

from .wiki import reject
from .wiki_expressions import InvalidExpression


class UnsupportedActivation(ValueError):
    pass


def compile_activation(definition):
    from .wiki_action_composition import compile_action
    try:
        return compile_action(definition)
    except InvalidExpression as error:
        raise UnsupportedActivation(str(error)) from error


def validate_activation(wiki, definition):
    from .wiki_action_composition import validate_action
    try:
        validate_action(wiki, definition)
    except InvalidExpression as error:
        reject("UNSUPPORTED_ACTIVATION_EXPRESSION", str(error))


def evaluate_activation(world_id, account_id, definition, holder_id, destination_id, tick, expected_edit):
    from .wiki_action_composition import evaluate_action
    bindings = {"holder": {"id": str(holder_id), "kind": "character"},
                "destination": {"id": str(destination_id), "kind": "place"}}
    return evaluate_action(world_id, account_id, definition, bindings, tick, expected_edit)[:4]
