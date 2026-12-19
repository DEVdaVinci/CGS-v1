from types import SimpleNamespace
from unittest import TestCase

from .review_context import reviewed_field_changes


def attribute(field, value, **details):
    return {"field": field, "value": value, **details}


def saved(payload, *, original=None, operation="save_selection"):
    return SimpleNamespace(
        payload=payload,
        proposal=SimpleNamespace(original=original) if original is not None else None,
        receipt=SimpleNamespace(operation=operation),
    )


class ReviewedFieldChangesTests(TestCase):
    def test_proposal_correction_exposes_only_keys_and_labels(self):
        original = {"description": "previous private description", "attributes": [
            attribute("Rank", "previous private value"), attribute("Age", "a secret value"),
            attribute("Weight", "unchanged"),
        ]}
        payload = {"description": "current description", "attributes": [
            attribute("Age", "current value"), attribute("Weight", "unchanged"),
        ]}
        self.assertEqual(reviewed_field_changes([saved(payload, original=original)]), {
            "fields": ["description"], "removed_attributes": ["Rank"], "changed_attributes": ["Age"],
        })

    def test_model_acceptance_preserves_previous_corrections_only(self):
        first = {"title": "One", "attributes": [attribute("Weight", "one")]}
        model = {**first, "title": "Two", "attributes": [*first["attributes"], attribute("Rank", "first")]}
        later = {**first, "description": "new", "attributes": [attribute("Weight", "two"), attribute("Colour", "new")]}
        self.assertEqual(reviewed_field_changes([
            saved(first, original=model), saved(later, original=later),
        ]), {"fields": ["title"], "removed_attributes": ["Rank"]})

    def test_approved_reintroduction_uses_latest_spelling_and_state(self):
        original = {"attributes": [attribute("Rank", "one")]}
        corrected = {"attributes": []}
        approved = {"attributes": [attribute("rank", "two")]}
        self.assertEqual(reviewed_field_changes([
            saved(corrected, original=original), saved(approved, original=approved),
        ]), {"changed_attributes": ["rank"]})

    def test_manual_edit_and_reversal_compare_saved_payloads(self):
        first = {"title": "One", "attributes": [attribute("Rank", "one")]}
        edited = {"title": "Two", "attributes": [attribute("Age", "two")]}
        self.assertEqual(reviewed_field_changes([
            saved(first, operation="create_manual"), saved(edited, operation="edit_record"),
            saved(first, operation="edit_record"),
        ]), {"fields": ["title"], "removed_attributes": ["Age"], "changed_attributes": ["Rank"]})

    def test_duplicate_labels_and_case_variants_are_compared_together(self):
        claims = [attribute("Rank", "one"), attribute("rank", "two")]
        before = {"attributes": claims}
        reordered = {"attributes": list(reversed(claims))}
        after = {"attributes": [claims[1]]}
        self.assertEqual(reviewed_field_changes([saved(reordered, original=before)]), {})
        self.assertEqual(reviewed_field_changes([saved(after, original=before)]), {
            "changed_attributes": ["rank"],
        })

    def test_no_history_or_ordinary_acceptance_has_no_metadata(self):
        payload = {"title": "Example", "attributes": [attribute("Rank", "one")]}
        self.assertEqual(reviewed_field_changes([]), {})
        self.assertEqual(reviewed_field_changes([saved(payload, original=payload)]), {})
        self.assertEqual(reviewed_field_changes([saved(payload, operation="reuse_personal")]), {})

    def test_missing_legacy_attribute_collection_is_equivalent_to_empty(self):
        self.assertEqual(reviewed_field_changes([
            saved({"attributes": []}, original={}),
        ]), {})
