"""Exact scope and independent narrative placement through authoring entry points."""
from copy import deepcopy
import json
import os
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient

from cgs.worlds.models import DraftPolicy, DraftRevision, WikiEntry, WikiWorld, WorldDraft
from cgs.worlds.services import create_world

from .analysis import claim_run, process_run
from .compact_output import compact_reading, compact_record
from .models import AuthoringConnection, AuthoringRecord, AuthoringRun, AuthoringWorkspace
from .test_contracts import content


@override_settings(WIKI_SYMBOLIC_HISTORY_WRITES=False)
class AuthoringScopeWorkflowTests(TransactionTestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="scope-workflow-owner", password="test-password")
        _, world = create_world(self.owner.pk, uuid4(), "Scope workflow fixture")
        self.world = world["world"]["id"]
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.connection = AuthoringConnection.objects.create(owner=self.owner, client_id="scope-workflow-test",
            subject="fixture-subject", label="Synthetic connection", enabled=True, plan_enabled=True,
            spending_confirmed=True, catalog=[{"id": "test-model", "label": "Synthetic model"}])
        response = self.post("/sessions", {"title": "Fixture editorial and world material", "world_id": self.world})
        self.assertEqual(response.status_code, 201, response.data)
        self.session = response.data["id"]
        self.workspace = AuthoringWorkspace.objects.get(pk=response.data["workspace_id"])

    def post(self, path, body):
        return self.client.post("/api/v1/authoring" + path, body, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid4()))

    @staticmethod
    def link(relation, target, role=""):
        return {"relation": relation, "target": str(target), "role": role, "qualifier": ""}

    @staticmethod
    def payload(title, **fields):
        value = content(title)
        del value["kind"]
        return {**value, **fields}

    def manual(self, kind, title, **fields):
        self.workspace.refresh_from_db()
        response = self.post(f"/workspaces/{self.workspace.pk}/records", {"kind": kind,
            "payload": self.payload(title, **fields), "expected_revision": self.workspace.revision})
        self.assertEqual(response.status_code, 201, response.data)
        return response.data["record"]["id"]

    def source(self, label, text):
        response = self.post(f"/sessions/{self.session}/sources", {"label": label, "kind": "transcript", "text": text})
        self.assertEqual(response.status_code, 201, response.data)
        return response.data["id"]

    def run_source(self, source_id, readings, synthesize, *, include_workspace=True, include_wiki=False, forbidden=(), context_scope=None):
        request = {"connection_id": str(self.connection.pk),
            "model": "test-model", "method": "selective", "source_ids": [source_id], "allow_provider": True,
            "include_workspace": include_workspace, "include_wiki": include_wiki}
        if context_scope is not None:
            request["context_scope"] = context_scope
        start = self.post(f"/sessions/{self.session}/runs", request)
        self.assertEqual(start.status_code, 202, start.data)
        run_id = start.data["run_id"]
        requests = []

        def infer(token, model, instructions, data, *, heartbeat=None):
            submitted = json.loads(data)
            requests.append(submitted)
            for value in forbidden:
                self.assertNotIn(value, data)
            if "original" in submitted:
                response = {"readings": [compact_reading(row) for row in readings],
                            "coverage": "checked", "unresolved": [], "limits": []}
            else:
                response = {"records": [compact_record(row) for row in synthesize(submitted["readings"])],
                            "feedback": [], "unresolved": [], "limitations": []}
            return json.dumps(response), {"input_tokens": 11, "output_tokens": 10, "total_tokens": 21}

        with patch.dict(os.environ, {"CGS_AUTHORING_SOURCE_WORKERS": "1"}), \
                patch("cgs.authoring.analysis.provider.access_token", return_value="synthetic"), \
                patch("cgs.authoring.analysis.provider.infer", side_effect=infer):
            for _ in range(30):
                run = AuthoringRun.objects.get(pk=run_id)
                if run.state not in ("queued", "running"):
                    break
                claim = claim_run()
                self.assertIsNotNone(claim)
                process_run(*claim)
            else:
                self.fail("Fixture analysis did not reach a terminal state.")
        self.assertTrue(requests)
        return run, requests

    @staticmethod
    def reading(key, kind, title, quote):
        return {"key": key, **content(title, kind=kind), "description": quote,
                "evidence": [{"quote": quote, "relation": "supports"}]}

    @staticmethod
    def candidate(readings, key, kind, title, **fields):
        supporting = [row["key"] for row in readings if row["title"] == title]
        return {"key": key, **content(title, kind=kind), "operation": "create", "reading_ids": supporting, **fields}

    def approve(self, run, proposal, **fields):
        path = f"/sessions/{self.session}/runs/{run.pk}/proposals/{proposal.pk}"
        revision = proposal.review_revision
        response = self.post(path, {"decision": "accept", "expected_revision": revision, **fields})
        self.assertEqual(response.status_code, 200, response.data)
        stale = self.post(path, {"decision": "reject", "expected_revision": revision})
        self.assertEqual(stale.status_code, 409, stale.data)
        proposal.refresh_from_db()
        return {"id": str(proposal.pk), "revision": proposal.review_revision}

    def save(self, run, selection):
        path = f"/sessions/{self.session}/runs/{run.pk}/save"
        response = self.post(path, {"selection": selection})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def snapshot(self):
        response = self.client.get(f"/api/v1/authoring/workspaces/{self.workspace.pk}")
        self.assertEqual(response.status_code, 200, response.data)
        return {record["id"]: deepcopy(record) for record in response.data["records"]}

    def test_work_specific_placement_move_preserves_world_time_dialogue_other_reveal_and_threads(self):
        # Supported generic editorial records are used without creating a new
        # work-version or audience projection schema in this fixture.
        goal = self.manual("goal", "Build suspense before the reveal", commitment="desired")
        self.assertEqual(set(self.snapshot()), {goal})
        series = self.manual("work", "Television series", classifications=["series", "original cut"])
        cut = self.manual("work", "Alternate cut", classifications=["alternate cut"])
        book = self.manual("work", "Companion book", classifications=["book"])
        episode_one = self.manual("episode", "Episode one", links=[self.link("part_of", series)])
        episode_two = self.manual("episode", "Episode two", links=[self.link("part_of", series), self.link("after", episode_one)])
        alternate_scene = self.manual("scene", "Alternate scene", links=[self.link("part_of", cut)])
        self.manual("chapter", "Companion chapter", links=[self.link("part_of", book)])
        unplaced = self.manual("scene", "Unplaced possibility", commitment="tentative")
        event = self.manual("event", "Signal at the gate", time={"domain": "world", "description": "",
            "lower": None, "upper": None, "exact": 14})
        dialogue = self.manual("dialogue", "Spoken signal", description="Look behind you.", links=[self.link("depicts", event)])
        alternate_reveal = self.manual("placement", "Alternate cut reveals signal", links=[
            self.link("part_of", alternate_scene), self.link("reveals", event), self.link("related_to", dialogue)])
        first_thread = self.manual("thread", "Suspicion thread", links=[self.link("related_to", episode_one), self.link("related_to", episode_two)])
        second_thread = self.manual("arc", "Unresolved payoff", commitment="open", links=[
            self.link("related_to", episode_two), self.link("related_to", first_thread), self.link("aims_at", goal)])
        direction = self.manual("direction", "Camera, prop and sound", commitment="desired",
            description="Hold the narrow frame, retain the unlit prop and use a distant bell.", links=[self.link("aims_at", goal)])
        intended = self.manual("audience", "Early viewer suspense", commitment="desired", description="Before seeing the signal, curiosity remains unresolved.",
            links=[self.link("part_of", episode_one), self.link("aims_at", goal)])
        predicted = self.manual("audience", "Alternate exposure prediction", commitment="predicted",
            links=[self.link("part_of", cut), self.link("perspective", alternate_reveal)])
        reported = self.manual("audience", "One reader response after the signal", commitment="reported",
            links=[self.link("part_of", book), self.link("perspective", event)])

        quote = "Show the signal in episode one, with the exact spoken line."
        source = self.source("Editorial direction", quote)
        readings = [self.reading("placement", "placement", "Original cut depiction", quote)]

        def synthesize(rows):
            return [self.candidate(rows, "placement", "placement", "Original cut depiction", description=quote,
                links=[self.link("part_of", episode_one), self.link("depicts", event), self.link("related_to", dialogue)])]

        run, _ = self.run_source(source, readings, synthesize)
        self.assertEqual(run.state, "complete", run.error_code)
        proposal = run.proposals.get(kind="placement")
        self.assertEqual({row["source_id"] for row in proposal.evidence}, {source})
        self.save(run, [self.approve(run, proposal)])
        placement = str(proposal.record_id)
        before = self.snapshot()
        moved = {**before[placement]["payload"], "links": [self.link("part_of", episode_two),
                 self.link("depicts", event), self.link("related_to", dialogue)]}
        path = f"/workspaces/{self.workspace.pk}/records/{placement}"
        response = self.post(path, {"operation": "edit", "expected_revision": 1, "payload": moved})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.post(path, {"operation": "edit", "expected_revision": 1,
                                          "payload": before[placement]["payload"]}).status_code, 409)
        after = self.snapshot()
        self.assertEqual(set(before), set(after))
        self.assertEqual(after[placement]["payload"], moved)
        self.assertEqual(after[placement]["revision"], 2)
        self.assertEqual(after[placement]["evidence"][:len(before[placement]["evidence"])], before[placement]["evidence"])
        for record_id in before.keys() - {placement}:
            self.assertEqual(after[record_id], before[record_id], record_id)
        self.assertEqual(after[event]["payload"]["time"]["exact"], 14)
        self.assertEqual(after[dialogue]["payload"]["description"], "Look behind you.")
        self.assertIn(self.link("reveals", event), after[alternate_reveal]["payload"]["links"])
        self.assertEqual(after[unplaced]["payload"]["links"], [])
        self.assertEqual(after[second_thread]["payload"]["commitment"], "open")
        self.assertIn("distant bell", after[direction]["payload"]["description"])
        self.assertEqual([after[row]["payload"]["commitment"] for row in (intended, predicted, reported)],
                         ["desired", "predicted", "reported"])
        self.assertFalse(any(link["target"] == alternate_reveal for link in after[intended]["payload"]["links"]))
        history = self.client.get("/api/v1/authoring" + path).data["history"]
        self.assertEqual([row["revision"] for row in history], [1, 2])
        self.assertEqual(history[0]["payload"], before[placement]["payload"])
        self.assertEqual(history[1]["payload"], moved)

    def test_sentry_scope_excludes_unselected_source_and_legacy_protected_ids_and_saves_explicit_group(self):
        room, builder = str(uuid4()), str(uuid4())
        bounds = {"x_min_cm": 0, "x_max_cm": 600, "y_min_cm": 0, "y_max_cm": 400}
        draft_url = f"/api/v1/worlds/{self.world}/draft"
        legacy_edits = [{"op": "add", "pointer": "/entities/" + room,
            "value": {"id": room, "kind": "place", "name": "Unshared geometrical room", "bounds": bounds, "visibility": "author"}},
            {"op": "add", "pointer": "/entities/" + builder,
             "value": {"id": builder, "kind": "actor", "name": "Reserved builder identity", "visibility": "author"}}]
        response = self.client.post(draft_url + "/edits", {"mode": "manual", "expected_revision": 0, "edits": legacy_edits},
                                    format="json", HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual(response.status_code, 200, response.data)
        draft = WorldDraft.objects.get(world_id=self.world)
        policy = deepcopy(DraftPolicy.objects.get(draft=draft, version=1).policy)
        policy["locked"] = [{"pointer": f"/entities/{room}/bounds", "all_writes": True}]
        policy["reserved"] = [{"pointer": f"/entities/{builder}", "all_writes": True}]
        DraftPolicy.objects.create(draft=draft, world_id=self.world, version=2, policy=policy, updated_by=self.owner)
        WorldDraft.objects.filter(pk=draft.pk).update(active_policy_version=2)
        original_legacy = deepcopy(DraftRevision.objects.get(draft=draft, revision=1).document)
        WikiWorld.objects.get_or_create(world_id=self.world)
        protected = WikiEntry.objects.create(wiki_id=self.world, kind="source", name="Restricted builder ledger", author_only=True,
                                             overview="Opaque unshared ledger token")
        private_text = "An author-only unselected transcript has a hidden password phrase."
        private_source = self.source("Unselected author-only text", private_text)
        sentry_quote, equipment_quote = "Create the sentry at the gate.", "Equip the sentry with a lantern."
        selected = self.source("Selected sentry brief", f"{sentry_quote} {equipment_quote}")
        readings = [self.reading("sentry", "person", "Gate sentry", sentry_quote),
                    self.reading("equipment", "item", "Gate lantern", equipment_quote)]
        forbidden = (room, builder, str(protected.pk), "Opaque unshared ledger token", private_source, private_text)

        def forbidden_update(rows):
            return [self.candidate(rows, "sentry", "person", "Gate sentry", description=sentry_quote,
                                   operation="update", target=builder)]

        invalid_run, _ = self.run_source(selected, readings, forbidden_update, include_workspace=False,
                                         include_wiki=True, forbidden=forbidden)
        self.assertIn(invalid_run.state, ("paused", "failed"))
        self.assertEqual(invalid_run.error_code, "invalid_update_target")
        self.assertFalse(invalid_run.proposals.exists())
        self.assertFalse(self.workspace.records.exists())

        def group(rows):
            return [self.candidate(rows, "sentry", "person", "Gate sentry", description=sentry_quote,
                                   group="sentry-equipment", requires=["equipment"]),
                    self.candidate(rows, "equipment", "item", "Gate lantern", description=equipment_quote,
                                   group="sentry-equipment", links=[self.link("related_to", "sentry", "equipment")])]

        run, requests = self.run_source(selected, readings, group, include_workspace=False, include_wiki=True, forbidden=forbidden)
        self.assertEqual(run.state, "complete", run.error_code)
        self.assertTrue(any("permitted_context" in request for request in requests))
        self.assertEqual(run.source_ids, [selected])
        sentry, equipment = run.proposals.get(kind="person"), run.proposals.get(kind="item")
        corrected = {**equipment.payload, "description": "A hooded lantern for the gate sentry."}
        equipment_path = f"/sessions/{self.session}/runs/{run.pk}/proposals/{equipment.pk}"
        edited = self.post(equipment_path, {"decision": "pending", "expected_revision": equipment.review_revision, "payload": corrected})
        self.assertEqual(edited.status_code, 200, edited.data)
        equipment.refresh_from_db()
        sentry.refresh_from_db()
        selected_rows = [self.approve(run, sentry), self.approve(run, equipment)]
        partial = self.post(f"/sessions/{self.session}/runs/{run.pk}/save", {"selection": selected_rows[:1]})
        self.assertEqual(partial.status_code, 409, partial.data)
        result = self.save(run, selected_rows)
        self.assertEqual(len(result["effects"]), 2)
        self.assertEqual(result["workspace_revision"], 1)
        saved_sentry = AuthoringRecord.objects.get(pk=sentry.record_id)
        saved_equipment = AuthoringRecord.objects.get(pk=equipment.record_id)
        self.assertEqual(saved_equipment.payload, corrected)
        self.assertEqual(saved_equipment.payload["links"][0]["target"], str(saved_sentry.pk))
        self.assertEqual({anchor["source_id"] for anchor in saved_sentry.evidence if "source_id" in anchor}, {selected})
        self.assertEqual({anchor["source_id"] for anchor in saved_equipment.evidence if "source_id" in anchor}, {selected})
        self.assertFalse(WikiEntry.objects.filter(wiki_id=self.world, name__in=["Gate sentry", "Gate lantern"]).exists())
        pub_path = f"/workspaces/{self.workspace.pk}/publication"
        selection = [{"id": row["id"], "revision": row["revision"]} for row in result["effects"]]
        preview = self.post(pub_path, {"operation": "preview", "selection": selection})
        self.assertEqual(preview.status_code, 200, preview.data)
        published = self.post(pub_path, {"operation": "publish", "selection": selection, "reviewed_digest": preview.data["digest"]})
        self.assertEqual(published.status_code, 200, published.data)
        saved_sentry.refresh_from_db()
        saved_equipment.refresh_from_db()
        self.assertEqual(WikiEntry.objects.get(pk=saved_sentry.canonical_id).name, "Gate sentry")
        self.assertEqual(WikiEntry.objects.get(pk=saved_equipment.canonical_id).overview, corrected["description"])
        self.assertEqual(DraftRevision.objects.get(draft=draft, revision=1).document, original_legacy)
        self.assertEqual(WorldDraft.objects.get(pk=draft.pk).head_revision, 1)
        self.assertEqual(DraftPolicy.objects.get(draft=draft, version=2).policy, policy)
        protected.refresh_from_db()
        self.assertEqual(protected.overview, "Opaque unshared ledger token")
        self.assertTrue(protected.author_only)

    def test_explicit_read_only_context_withholds_linked_endpoints_and_rejects_reserved_draft_and_canonical_alias(self):
        secret_draft = self.manual("note", "Hidden unrelated endpoint token", description="Hidden endpoint description token")
        room = self.manual("place", "Gate room geometry", description="Six by four metre room; preserve the bounds.",
                           links=[self.link("related_to", secret_draft)])
        builder = self.manual("person", "Reserved builder")
        selection = [{"id": builder, "revision": 1}]
        pub_path = f"/workspaces/{self.workspace.pk}/publication"
        preview = self.post(pub_path, {"operation": "preview", "selection": selection})
        self.assertEqual(preview.status_code, 200, preview.data)
        result = self.post(pub_path, {"operation": "publish", "selection": selection, "reviewed_digest": preview.data["digest"]})
        self.assertEqual(result.status_code, 200, result.data)
        canonical_builder = str(AuthoringRecord.objects.get(pk=builder).canonical_id)
        hidden_wiki = WikiEntry.objects.create(wiki_id=self.world, kind="source", name="Hidden Wiki scope token", author_only=True)
        quote = "Equip the gate sentry with a lantern."
        source = self.source("Selected task", quote)
        readings = [self.reading("task", "person", "Gate sentry", quote)]
        scope = {"workspace_ids": [room, builder], "wiki_ids": [canonical_builder], "read_only_ids": [room, canonical_builder]}
        forbidden = (secret_draft, "Hidden unrelated endpoint token", "Hidden endpoint description token",
                     str(hidden_wiki.pk), "Hidden Wiki scope token")
        start_body = {"connection_id": str(self.connection.pk), "model": "test-model", "method": "selective",
                      "source_ids": [source], "allow_provider": True, "include_workspace": True, "include_wiki": True}
        options = self.client.get(f"/api/v1/authoring/sessions/{self.session}/context-options")
        self.assertEqual(options.status_code, 200, options.data)
        self.assertEqual({row["id"] for row in options.data["workspace"]}, {room, builder, secret_draft})
        self.assertEqual({row["id"] for row in options.data["wiki"]}, {canonical_builder})
        self.assertEqual(next(row for row in options.data["workspace"] if row["id"] == room)["linked_ids"], [secret_draft])
        rejected = self.post(f"/sessions/{self.session}/runs", {**start_body, "context_scope": {**scope,
                             "read_only_ids": [canonical_builder]}})
        self.assertEqual(rejected.status_code, 400, rejected.data)
        rejected = self.post(f"/sessions/{self.session}/runs", {**start_body, "context_scope": {**scope,
                             "wiki_ids": [canonical_builder, str(hidden_wiki.pk)]}})
        self.assertEqual(rejected.status_code, 404, rejected.data)
        baseline = self.snapshot()

        attacks = [("place", room, "update", ""), ("person", builder, "update", ""),
                   ("person", "", "create", canonical_builder)]
        for kind, target, operation, canonical_ref in attacks:
            with self.subTest(kind=kind, operation=operation, target=target):
                def attack(rows):
                    return [self.candidate(rows, "attack", kind, "Gate sentry", description=quote,
                                           operation=operation, target=target, canonical_ref=canonical_ref)]

                run, requests = self.run_source(source, readings, attack, include_wiki=True,
                                                 context_scope=scope, forbidden=forbidden)
                self.assertIn(run.state, ("paused", "failed"))
                self.assertEqual(run.error_code, "reserved_context_update")
                self.assertFalse(run.proposals.exists())
                self.assertEqual(self.snapshot(), baseline)
                records = {row["id"]: row for row in run.context["records"]}
                self.assertEqual(set(records), {room, builder})
                self.assertTrue(records[room]["write_reserved"])
                self.assertTrue(records[builder]["write_reserved"])
                self.assertEqual(records[room]["payload"]["links"], [])
                self.assertEqual(run.context["wiki_catalog"][0]["id"], canonical_builder)
                self.assertTrue(run.context["wiki_catalog"][0]["write_reserved"])
                self.assertTrue(any(room in json.dumps(request) and canonical_builder in json.dumps(request) for request in requests))

        def permitted(rows):
            return [self.candidate(rows, "sentry", "person", "Gate sentry", description=quote,
                                   links=[self.link("related_to", room)])]

        run, _ = self.run_source(source, readings, permitted, include_wiki=True, context_scope=scope, forbidden=forbidden)
        self.assertEqual(run.state, "complete", run.error_code)
        proposal = run.proposals.get()
        self.save(run, [self.approve(run, proposal)])
        after = self.snapshot()
        self.assertEqual({record_id: after[record_id] for record_id in baseline}, baseline)
        self.assertEqual(after[str(proposal.record_id)]["payload"]["links"], [self.link("related_to", room)])

    def test_intervening_workspace_edit_prevents_applying_old_review(self):
        quote = "The sentry carries a badge."
        source = self.source("A different task", quote)
        readings = [self.reading("badge", "item", "Badge", quote)]
        run, _ = self.run_source(source, readings,
                                 lambda rows: [self.candidate(rows, "badge", "item", "Badge", description=quote)])
        self.assertEqual(run.state, "complete", run.error_code)
        proposal = run.proposals.get()
        selection = [self.approve(run, proposal)]
        independent = self.manual("note", "Intervening independent author edit")
        stale = self.post(f"/sessions/{self.session}/runs/{run.pk}/save", {"selection": selection})
        self.assertEqual(stale.status_code, 409, stale.data)
        self.assertEqual(set(self.snapshot()), {independent})
        self.assertFalse(AuthoringRecord.objects.filter(pk=proposal.record_id).exists())
