from copy import deepcopy
from uuid import uuid4

from django.test import SimpleTestCase

from .wiki_authority_revision_intent import logical_revisions
from .wiki_rule_wire import rule_validator


class RevisionIntentTests(SimpleTestCase):
    def test_corrections_cannot_jump_to_an_absent_or_already_replaced_record(self):
        family, original, first, second = map(str, (uuid4(), uuid4(), uuid4(), uuid4()))
        base = {"id": original, "revision": 1, "definition": {"family": family}}
        def correction(identity, number, target):
            return {"id": identity, "revision": number, "definition": {"family": family, "format_version": 3,
                "revision_intent": {"kind": "correction", "corrects": target}}}
        with self.assertRaisesRegex(ValueError, "earlier same-family"):
            logical_revisions([correction(first, 2, original)])
        with self.assertRaisesRegex(ValueError, "current corrected record"):
            logical_revisions([base, correction(first, 2, original), correction(second, 3, original)])

    def test_wire_requires_the_explicit_reader_and_named_correction_target(self):
        identity = str(uuid4())
        definition = {"family": identity, "entry": identity, "purpose": "compliance", "roles": {"subject": "person"},
            "registry": identity, "effective": {"kind": "constraints", "terms": [{"kind": "exact", "tick": 0}]},
            "expression": {"kind": "const", "value": {"kind": "boolean", "value": True}}, "source": []}
        validator = rule_validator("Definition")
        self.assertTrue(validator.is_valid(definition))
        proposed = {**definition, "revision_intent": {"kind": "correction", "corrects": identity}}
        self.assertFalse(validator.is_valid(proposed))
        proposed["format_version"] = 3
        self.assertTrue(validator.is_valid(proposed))
        self.assertFalse(validator.is_valid({**definition, "format_version": 3}))
        missing = deepcopy(proposed)
        del missing["revision_intent"]["corrects"]
        self.assertFalse(validator.is_valid(missing))
