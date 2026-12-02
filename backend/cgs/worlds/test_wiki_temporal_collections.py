from copy import deepcopy
import json
from django.db import transaction
from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures
from .models import WikiWorld
from .wiki_temporal_inventory import read_author_inherited_temporal_slot
from .wiki_temporal_query import CanonicalReadPlan, TemporalReadKey, READ_PLAN_PROFILE, evaluate_author_read_plan
from .wiki_temporal_source import proposed_temporal_source
from .wiki_temporal_writes import write_history_coverage


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalCollectionTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact

    def corpus(self):
        self.actor, self.peer = self.entry("Mira", "person"), self.entry("Tarin", "person")
        self.source = self.entry("Complete family register", "source")

    def coverage(self, *, selection="collection", member=None, initial=True, start=0, through=10):
        wiki = WikiWorld.objects.get(pk=self.world)
        with transaction.atomic(), proposed_temporal_source(self.world, self.edit):
            identity, _ = write_history_coverage(wiki, {"entry_id": self.actor, "field": "sibling",
                "selection": selection, "member_value": member, "scope": "all_producers", "initial_state_complete": initial,
                "basis": "world_authored_canon", "source_id": self.source,
                "from": {"kind": "tick", "tick": start}, "through": {"kind": "tick", "tick": through}})
            self.edit += 1
            wiki.edit_counter = self.edit
            wiki.save(update_fields=["edit_counter"])
        return identity

    def test_complete_collection_evidence_can_prove_one_members_absence(self):
        self.corpus()
        self.coverage()
        result, _ = read_author_inherited_temporal_slot(self.world, self.owner.pk, self.actor, "sibling",
            source_edit=self.edit, member_value=self.peer, tick=5)
        self.assertEqual(result.state, "absent")

    def collect(self, tick=5):
        key = TemporalReadKey.capture(self.actor, "sibling", {"kind": "tick", "tick": tick}, collection=True)
        result, capture = evaluate_author_read_plan(self.world, self.owner.pk, source_edit=self.edit,
            initial_keys=[key], operation=lambda view: view.read(key))
        return result, capture, key

    def test_empty_scan_and_one_members_certificate_do_not_close_the_collection(self):
        self.corpus()
        initial, _, _ = self.collect()
        self.assertEqual(json.loads(initial.value_json)["coverage"], "partial")
        self.coverage(selection="slot", member=self.peer)
        result, capture, key = self.collect()
        self.assertEqual(json.loads(result.value_json), {"scope": "asserted", "coverage": "partial", "members": [], "unresolved_members": []})
        self.assertEqual(capture["version"], 2)
        self.coverage()
        complete, _, _ = self.collect()
        self.assertEqual(json.loads(complete.value_json)["coverage"], "complete")
        self.assertEqual(CanonicalReadPlan.reopen(capture).evaluate(lambda view: view.read(key)), result)
        disguised = deepcopy(capture)
        disguised.update(version=1, profile=READ_PLAN_PROFILE)
        with self.assertRaises(ValueError):
            CanonicalReadPlan.reopen(disguised)

    def test_change_history_without_initial_inventory_is_not_complete(self):
        self.corpus()
        self.coverage(initial=False)
        result, _, _ = self.collect()
        self.assertEqual(json.loads(result.value_json)["coverage"], "partial")

    def test_chained_collection_scopes_keep_known_members_and_explicit_closure(self):
        self.corpus()
        self.fact(self.actor, "sibling", self.peer)
        self.coverage(start=0, through=5)
        self.coverage(initial=False, start=5, through=10)
        result, capture, key = self.collect(7)
        self.assertEqual(json.loads(result.value_json), {"scope": "asserted", "coverage": "complete",
            "members": [{"value": self.peer, "unit": None}], "unresolved_members": []})
        self.assertEqual(CanonicalReadPlan.reopen(capture).evaluate(lambda view: view.read(key)), result)
