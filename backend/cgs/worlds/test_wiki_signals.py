from django.test import TransactionTestCase, override_settings

from . import test_wiki as fixtures


@override_settings(WIKI_SIGNAL_WRITES=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SignalTests(TransactionTestCase):
    setUp = fixtures.WikiTests.setUp
    sign_in = fixtures.WikiTests.sign_in
    post = fixtures.WikiTests.post
    apply = fixtures.WikiTests.apply
    entry = fixtures.WikiTests.entry
    fact = fixtures.WikiTests.fact
    article = fixtures.WikiTests.article

    def dispatch(self):
        self.viewer = self.entry("Viewer", "person")
        self.peer = self.entry("Other viewer", "person")
        self.sensor = self.entry("Watch glass", "item", author_only=True)
        self.receiver = self.entry("Station", "item")
        self.carrier = self.entry("Private channel", "relation", author_only=True)
        self.gate = self.entry("North gate")
        self.source = self.entry("Survey log", "source")
        self.fact_id = self.fact(self.gate, "status", "Open", start=10)
        self.link = self.fact(self.sensor, "signal_recipient", self.receiver, qualifier_id=self.carrier,
            start=9, until_tick=11, author_only=True)
        self.capture = self.apply({"op": "capture_signal", "sensor_id": self.sensor, "about_tick": 10,
            "source_kind": "assertion", "source_id": self.fact_id})
        return {"op": "deliver_signal", "capture_id": self.capture, "observer_id": self.viewer,
            "link_id": self.link, "learned_at": 12, "transport": "at_dispatch"}

    def test_broken_link_preserves_capture_and_only_an_explicit_delivery_teaches_the_viewer(self):
        from .models import WikiObservation
        delivery = self.dispatch()
        self.assertFalse(WikiObservation.objects.exists())
        rejected = self.post({**delivery, "transport": "through_receipt"})
        self.assertEqual(rejected.status_code, 422)
        self.assertIn("SIGNAL_INTERRUPTED", str(rejected.json()))
        self.assertFalse(WikiObservation.objects.exists())
        self.apply({"op": "correct_fact", "assertion_id": self.fact_id, "value": "Closed"})
        identity = self.apply(delivery)
        original = WikiObservation.objects.get()
        self.assertEqual((original.value, original.about_tick, original.learned_at), ("Open", 10, 12))
        self.assertEqual(str(original.assertion_id), self.fact_id)
        self.assertEqual(self.article(self.viewer, 11, self.viewer)["observations"], [])
        self.assertEqual(self.article(self.peer, 12, self.peer)["observations"], [])
        permitted = self.article(self.gate, 12, self.viewer)
        self.assertEqual(permitted["observations"][0]["value"], "Open")
        for private in (self.sensor, self.carrier, self.receiver, self.link, self.capture, self.fact_id, "Closed"):
            self.assertNotIn(private, str(permitted))
        saved = self.article(self.gate, 12)["signals"]["captures"][0]
        self.assertEqual(saved["value"], "Open")
        self.assertEqual(saved["deliveries"][0]["id"], identity)
        self.assertEqual(saved["deliveries"][0]["observation_id"], str(original.pk))
        finding, = self.article(self.gate, 12)["findings"]
        self.assertEqual(finding["code"], "OBSERVATION_SOURCE_CHANGED")
        self.assertEqual(finding["record_ids"], [self.fact_id, str(original.pk)])

    def test_observation_discrepancy_is_reviewed_in_either_delivery_order(self):
        from .models import WikiObservation

        delivery = self.dispatch()
        self.apply(delivery)
        original = WikiObservation.objects.get()
        self.assertEqual(self.article(self.gate, 12)["findings"], [])
        self.apply({"op": "correct_fact", "assertion_id": self.fact_id, "value": "Closed"})
        finding, = self.article(self.gate, 12)["findings"]
        self.assertEqual(finding["code"], "OBSERVATION_SOURCE_CHANGED")
        self.assertEqual(finding["record_ids"], [self.fact_id, str(original.pk)])
        self.apply({"op": "set_rule_policy", "policy": "strict"})
        rejected = self.post({**delivery, "observer_id": self.peer})
        self.assertEqual(rejected.status_code, 422, rejected.json())
        self.assertEqual(rejected.json()["field_errors"][0]["code"], "NEW_CONSISTENCY_CONFLICT")
        self.assertEqual(WikiObservation.objects.count(), 1)
        self.assertEqual(self.article(self.gate, 12, self.viewer)["observations"][0]["value"], "Open")
        self.assertEqual(self.article(self.peer, 12, self.peer)["observations"], [])

    def test_directed_link_invokes_pinned_reader_without_creating_a_delivery(self):
        from .models import WikiObservation, WikiSignalDelivery
        from .test_wiki_mechanisms import MechanismTests
        from .test_wiki_action_composition import ref, role, text
        from .test_wiki_expressions import call, literal
        from .wiki_mechanisms import mechanism_preview
        self.dispatch()
        reader, _ = MechanismTests.mechanism(self, roles={"subject": "place"},
            outputs={"reading": call("O02", subject=role("subject"), field=text("status"))})
        connected = call("O07", subject=role("sensor"), field=text("signal_recipient"),
            target=role("receiver"), qualifier=role("carrier"), coverage=literal("boolean", value=True))
        read = call("O24", definition=ref("definition_revision", reader), output=text("reading"), subject=role("subject"))
        bindings = {"subject": ("place", self.gate), "sensor": ("item", self.sensor), "receiver": ("item", self.receiver),
            "carrier": ("relation", self.carrier), "viewer": ("character", self.viewer)}
        revision, definition = MechanismTests.mechanism(self, roles={k: kind for k, (kind, _) in bindings.items()},
            outputs={"message": call("O15", connected, read, text("Disconnected")), "viewer": role("viewer")})
        for tick, expected in ((10, "Open"), (11, "Disconnected")):
            request = {"kind": "preview", "version": 1, "purpose": "mechanism",
                "subject": {"id": definition["entry"], "kind": "process"},
                "definition": {"kind": "saved", "revision": revision},
                "bindings": {k: {"kind": kind, "id": identity} for k, (kind, identity) in bindings.items()},
                "inputs": {}, "overlay": [], "frame": {"world": self.world, "branch": self.world,
                    "source_edit": self.edit, "perspective": {"kind": "canon"},
                    "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": tick}]}}}
            result = mechanism_preview(self.world, self.owner.pk, definition, request, [revision])
            self.assertEqual(result["reasons"][0]["code"], "MECHANISM_READY")
            self.assertIn(text(expected)["value"], result["outcome"]["value"]["members"])
        self.assertFalse(WikiObservation.objects.exists())
        self.assertFalse(WikiSignalDelivery.objects.exists())

    def test_delivered_claim_remains_attributed_and_an_unrelated_sensor_cannot_use_the_link(self):
        from .models import WikiObservation
        delivery = self.dispatch()
        speaker = self.entry("Witness", "person")
        claim = self.apply({"op": "record_claim", "entry_id": self.gate, "field": "status",
            "value": "Barred", "tick": 10, "speaker_id": speaker})
        source = {"op": "capture_signal", "sensor_id": self.sensor, "about_tick": 10,
            "source_kind": "claim", "source_id": claim}
        self.assertIn("SIGNAL_SOURCE_TIME", str(self.post({**source, "about_tick": 9}).json()))
        unrelated = self.apply({**source, "sensor_id": self.receiver})
        self.assertIn("INVALID_RECORD", str(self.post({**delivery, "capture_id": unrelated}).json()))
        self.assertFalse(WikiObservation.objects.exists())
        self.apply({**delivery, "capture_id": self.apply(source)})
        evidence = self.article(self.gate, 12, self.viewer)["observations"]
        self.assertEqual([(row["source_kind"], row["speaker_id"], row["value"]) for row in evidence],
                         [("claim", speaker, "Barred")])
        self.assertIsNone(WikiObservation.objects.get().assertion_id)

    def test_raw_sample_reveals_only_the_explicit_reading_after_delivery(self):
        from .models import WikiAssertion, WikiEntry, WikiObservation
        from .wiki_actor_evidence import known_entries_for
        delivery = self.dispatch()
        subject = self.entry("Uncharted beacon", "item")
        raw = {"op": "capture_signal", "sensor_id": self.sensor, "about_tick": 10, "source_kind": "sample",
            "source_id": self.source, "sample": {"entry_id": subject, "field": "mass_kg", "value": "7"}}
        delivery["capture_id"] = self.apply(raw)
        self.assertFalse(WikiAssertion.objects.filter(entry_id=subject, field="mass_kg").exists())
        viewer = WikiEntry.objects.get(pk=self.viewer)
        self.assertFalse(known_entries_for(viewer, 12, [subject]))
        self.assertEqual(self.post({**delivery, "learned_at": 9}).status_code, 422)
        identity = self.apply(delivery)
        self.assertFalse(WikiObservation.objects.exists())
        self.assertEqual(self.article(self.viewer, 11, self.viewer)["sensor_samples"], [])
        self.assertEqual(self.article(self.peer, 12, self.peer)["sensor_samples"], [])
        self.assertEqual(known_entries_for(viewer, 12, [subject, self.sensor, self.carrier, self.source]), {subject})
        evidence = self.article(self.viewer, 12, self.viewer)["sensor_samples"]
        self.assertEqual(len(evidence), 1)
        self.assertEqual((evidence[0]["id"], evidence[0]["entry_id"], evidence[0]["value"]), (identity, subject, "7"))
        for private in (self.sensor, self.source, self.link, self.receiver, self.carrier):
            self.assertNotIn(private, str(evidence))
        self.assertIn("DUPLICATE_SIGNAL", str(self.post(delivery).json()))
        hidden = self.apply({**raw, "sample": {**raw["sample"], "author_only": True}})
        self.assertIn("PRIVATE_EVIDENCE", str(self.post({**delivery, "capture_id": hidden}).json()))

    def test_signal_archive_and_original_observation_survive_role_separated_rollback(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        from psycopg import sql
        from .models import WikiSignalCapture, WikiSignalDelivery, WikiObservation
        from .test_wiki_authority_preview import AuthorityPreviewTests
        from .wiki_temporal_runtime import retire_runtime_logins
        schema = dict(connection.settings_dict)
        models = [WikiSignalCapture, WikiSignalDelivery]
        with AuthorityPreviewTests.runtime(self) as (admin, _, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=schema["NAME"])
            self.apply(self.dispatch())
            original = [list(model.objects.values()) for model in models]
            observation = WikiObservation.objects.values().get()
            runtime = dict(connection.settings_dict)
            connection.close()
            connection.settings_dict.update(schema)
            latest = MigrationExecutor(connection).loader.graph.leaf_nodes("worlds")
            try:
                target = [("worlds", "0071_subject_position")]
                downgrade = MigrationExecutor(connection)
                downgrade.migrate(target)
                historical = downgrade.loader.project_state(target).apps.get_model("worlds", "WikiObservation")
                stored = historical.objects.values().get()
                self.assertEqual(stored, {key: observation[key] for key in stored})
                with connection.cursor() as cursor:
                    for model in models:
                        table = model._meta.db_table
                        cursor.execute("SELECT current_user, to_regclass(%s), to_regclass(%s)", [table, table + "_archive_v1"])
                        self.assertEqual(cursor.fetchone(), (schema["USER"], None, table + "_archive_v1"))
            finally:
                try:
                    MigrationExecutor(connection).migrate(latest)
                finally:
                    connection.close()
                    connection.settings_dict.update(runtime)
            admin.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(
                sql.Identifier(runtime["USER"])))
            self.assertEqual([list(model.objects.values()) for model in models], original)
            self.assertEqual(WikiObservation.objects.values().get(), observation)
            with connection.cursor() as cursor:
                for model in models:
                    table = model._meta.db_table
                    cursor.execute("SELECT current_user, to_regclass(%s), to_regclass(%s)", [table, table + "_archive_v1"])
                    self.assertEqual(cursor.fetchone(), (runtime["USER"], table, None))
