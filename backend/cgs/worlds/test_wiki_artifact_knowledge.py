from copy import deepcopy
import json
from uuid import uuid4

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from . import test_wiki as fixtures, test_wiki_audience as audience
from .models import WikiArtifactObservation, WikiEntry, WikiGrantEvaluation, WikiLearnedAbility, WikiObservation, WikiWorld
from .wiki_artifact_knowledge import artifact_metadata, eligible_artifacts, public_artifact


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ArtifactKnowledgeTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    discover = fixtures.WikiTests.discover
    article = fixtures.WikiTests.article
    setup_audience = audience.AudienceDisclosureTests.setup_audience

    def teach(self, kind, identity, **changes):
        return self.apply({"op": "record_artifact_observation", "observer_id": self.holder,
            "source_kind": kind, "source_id": identity, "learned_at": 5, **changes})

    def test_definition_identity_discovery_does_not_teach_a_rule_and_lessons_capture_the_selected_revision(self):
        self.setup_audience()
        self.assertEqual(self.article(self.holder, 5, self.holder)["artifact_knowledge"], [])
        lesson = self.teach("definition_revision", self.revision)
        self.assertEqual(self.article(self.holder, 4, self.holder)["artifact_knowledge"], [])
        projected = self.article(self.holder, 5, self.holder)["artifact_knowledge"][0]
        self.assertEqual((projected["id"], projected["revision"], projected["purpose"]), (lesson, self.revision, "acquisition"))
        self.assertNotIn("source_edit", projected)
        self.assertNotIn("source_id", projected)
        original = deepcopy(WikiArtifactObservation.objects.get(pk=lesson).snapshot)
        changed = deepcopy(self.definition)
        changed["expression"]["args"][0]["args"][1]["args"][1]["value"]["decimal"] = "20"
        self.apply({"op": "save_definition_revision", "version": 1, "supersedes": self.revision, "definition": changed, "policy": "flag"})
        self.assertEqual(WikiArtifactObservation.objects.get(pk=lesson).snapshot, original)
        self.assertEqual(self.article(self.holder, 5, self.holder)["artifact_knowledge"][0]["revision"], self.revision)

    def test_explicit_award_knowledge_omits_private_provenance_and_does_not_change_canonical_checks(self):
        self.setup_audience()
        award = self.apply({"op": "record_quest_award", "holder_id": self.holder, "ability_id": self.ability,
            "issuer_id": self.issuer, "source_id": self.private, "from_tick": 0})
        before = (list(WikiLearnedAbility.objects.values()), list(WikiGrantEvaluation.objects.values()), list(WikiObservation.objects.values()))
        lesson = self.teach("quest_award", award, learning_source_id=self.private, learning_note="A disclosed authorization.")
        row = WikiArtifactObservation.objects.get(pk=lesson)
        projected = public_artifact(row, {self.holder, self.ability, self.issuer})
        self.assertEqual(projected["holder"], self.holder)
        self.assertEqual(projected["learning_note"], "A disclosed authorization.")
        self.assertNotIn(self.private, json.dumps(projected))
        self.assertNotIn(award, json.dumps(projected))
        self.assertEqual(before, (list(WikiLearnedAbility.objects.values()), list(WikiGrantEvaluation.objects.values()), list(WikiObservation.objects.values())))
        self.assertEqual(self.article(self.holder, 4, self.holder)["artifact_knowledge"], [])
        self.assertEqual(self.article(self.holder, 5, self.holder)["artifact_knowledge"][0]["id"], lesson)
        self.assertEqual(self.article(self.holder, 5, self.peer)["artifact_knowledge"], [])

    def test_private_references_require_a_private_lesson_and_later_visibility_revocation_hides_public_metadata(self):
        self.setup_audience()
        private_issuer = self.entry("Protected issuer", "group", author_only=True)
        definition = deepcopy(self.definition); definition["family"] = str(uuid4())
        definition["expression"]["bindings"]["issuer"]["value"]["ref"]["id"] = private_issuer
        revision = self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None, "definition": definition, "policy": "flag"})
        before = self.edit
        rejected = self.post({"op": "record_artifact_observation", "source_kind": "definition_revision", "source_id": revision,
                              "observer_id": self.holder, "learned_at": 5})
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertEqual(self.edit, before)
        self.assertFalse(WikiArtifactObservation.objects.exists())
        self.teach("definition_revision", revision, author_only=True)
        public = self.teach("definition_revision", self.revision)
        self.assertEqual([row["id"] for row in self.article(self.holder, 5, self.holder)["artifact_knowledge"]], [public])
        WikiEntry.objects.filter(pk=self.issuer).update(author_only=True)
        self.assertEqual(self.article(self.holder, 5, self.holder)["artifact_knowledge"], [])

    def test_missing_foreign_and_read_only_source_attempts_cannot_create_a_lesson(self):
        self.setup_audience()
        from .services import create_world
        from .models import WikiRuleFamily, WikiRuleRevision, WorldAccess
        from .tests import provision
        _, foreign = create_world(self.owner.pk, uuid4(), "Foreign knowledge")
        wiki = WikiWorld.objects.create(world_id=foreign["world"]["id"])
        entry = WikiEntry.objects.create(wiki=wiki, name="Foreign ability", kind="ability")
        family = WikiRuleFamily.objects.create(entry=entry)
        definition = deepcopy(self.definition); definition.update(entry=str(entry.pk), family=str(family.pk))
        revision = WikiRuleRevision.objects.create(family=family, revision=1, source_edit=0, definition=definition)
        responses = []
        for identity in (str(revision.pk), str(uuid4())):
            response = self.post({"op": "record_artifact_observation", "source_kind": "definition_revision", "source_id": identity,
                                  "observer_id": self.holder, "learned_at": 5})
            self.assertEqual(response.status_code, 404)
            responses.append(response.json())
        self.assertEqual(*responses)
        reader = provision("lesson-reader")
        WorldAccess.objects.create(world_id=self.world, account=reader, role="editor", capabilities=[], enabled=True)
        browser, token = self.sign_in(reader)
        response = self.post({"op": "record_artifact_observation", "source_kind": "definition_revision", "source_id": self.revision,
                              "observer_id": self.holder, "learned_at": 5}, browser=browser, token=token)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(WikiArtifactObservation.objects.exists())

    def test_metadata_paging_filters_private_rows_before_paging_and_never_selects_expression_trees(self):
        self.setup_audience()
        source = {"kind": "definition_revision", "revision": self.revision, "definition": deepcopy(self.definition)}
        # Large retained artifacts exercise transfer; metadata has no use for this tree.
        source["definition"]["expression"]["retained_fixture_padding"] = "x" * 200_000
        observer = WikiEntry.objects.get(pk=self.holder)
        WikiArtifactObservation.objects.bulk_create([WikiArtifactObservation(observer=observer, definition_revision_id=self.revision,
            snapshot=source, public_refs=[self.holder, self.ability], source_edit=self.edit, learned_at=0, author_only=True) for _ in range(105)] +
            [WikiArtifactObservation(observer=observer, definition_revision_id=self.revision, snapshot=source,
                public_refs=[self.holder, self.ability], source_edit=self.edit, learned_at=1) for _ in range(7)])
        with CaptureQueriesContext(connection) as queries:
            page1, more = artifact_metadata(eligible_artifacts(observer, 5), available={self.holder, self.ability}, limit=3)
        self.assertTrue(more)
        page2, more = artifact_metadata(eligible_artifacts(observer, 5), available={self.holder, self.ability}, offset=3, limit=3)
        self.assertTrue(more)
        page3, more = artifact_metadata(eligible_artifacts(observer, 5), available={self.holder, self.ability}, offset=6, limit=3)
        self.assertFalse(more)
        self.assertEqual(len({row["id"] for row in page1 + page2 + page3}), 7)
        self.assertLess(len(json.dumps(page1 + page2 + page3)), 10_000)
        self.assertTrue(all('."snapshot",' not in query["sql"] for query in queries))
        path = self.path + "/entries/" + self.holder + "/artifact-knowledge"
        projected = self.browser.get(path, {"at": 5, "view_as": self.holder, "offset": 3})
        self.assertEqual(projected.status_code, 200, projected.json())
        self.assertEqual(len(projected.json()["lessons"]), 4)
        self.assertFalse(projected.json()["more"])
        self.assertEqual(projected.json()["next_offset"], 7)
        self.assertNotIn("source_edit", projected.content.decode())
        self.assertEqual(self.browser.get(path, {"at": 5, "view_as": self.peer}).status_code, 404)

    def test_rollback_archives_and_reupgrade_restores_every_snapshot_and_legacy_observation(self):
        self.setup_audience()
        lesson = self.teach("definition_revision", self.revision)
        original = list(WikiArtifactObservation.objects.values())
        legacy = list(WikiObservation.objects.order_by("pk").values())
        try:
            MigrationExecutor(connection).migrate([("worlds", "0051_bounded_author_previews")])
            with connection.cursor() as cursor:
                cursor.execute('SELECT id FROM worlds_wikiartifactobservation_archive_v1')
                self.assertEqual([str(row[0]) for row in cursor.fetchall()], [lesson])
            self.assertEqual(list(WikiObservation.objects.order_by("pk").values()), legacy)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("worlds"))
        self.assertEqual(list(WikiArtifactObservation.objects.values()), original)
        self.assertEqual(list(WikiObservation.objects.order_by("pk").values()), legacy)
