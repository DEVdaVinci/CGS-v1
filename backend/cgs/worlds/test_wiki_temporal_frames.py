from copy import deepcopy
import json
from uuid import UUID, uuid4, uuid5
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase, override_settings

from . import test_wiki_temporal_grants as fixtures
from . import test_wiki_action_composition as action_fixtures
from . import test_wiki_temporal_eligibility as preview_fixtures
from .models import WikiLearnedAbility, WikiWorld, MutationReceipt, WikiRuleWork, WikiRuleWorkChunk
from .test_wiki_expressions import call, quantity, literal
from .test_wiki_action_composition import ref, role
from .wiki_temporal_frames import compute_working_frame, replay_working_frame
from .wiki_temporal_runtime import retire_runtime_logins
from .wiki_preview_profiles import AUTHOR_FRAME_PROFILE, LEGACY_AUTHOR_FRAME_PROFILE
from .wiki_rule_preview import preview_rating_candidate
from .wiki_work_budget import profile
from .wiki_work_queue import process_profile
from .services import digest_json


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TemporalFrameTests(TransactionTestCase):
    setUp = fixtures.TemporalGrantTests.setUp
    sign_in = fixtures.TemporalGrantTests.sign_in
    post = fixtures.TemporalGrantTests.post
    apply = fixtures.TemporalGrantTests.apply
    entry = fixtures.TemporalGrantTests.entry
    fact = fixtures.TemporalGrantTests.fact
    runtime = fixtures.TemporalGrantTests.runtime
    definition = action_fixtures.ActionCompositionTests.definition
    cost = action_fixtures.ActionCompositionTests.cost
    read = action_fixtures.ActionCompositionTests.read
    evaluate = action_fixtures.ActionCompositionTests.evaluate
    request = preview_fixtures.TemporalEligibilityTests.request
    http_preview = preview_fixtures.TemporalEligibilityTests.http_preview

    def corpus(self, exact=False):
        self.holder = self.entry("Mira", "person")
        self.ability = self.entry("Ward step", "ability")
        self.resource = self.entry("Reserve", "resource")
        self.source = self.entry("Dated reserve account", "source")
        prior = self.apply({"op": "record_fact", "entry_id": self.holder, "field": "resource_amount",
            "qualifier_id": self.resource, "value": "5", "from_tick": 0})
        self.opening = self.apply({"op": "record_event", "name": "Reserve increase", "date_precision": "exact" if exact else "bounded",
            "tick": 2 if exact else None, "start_tick": None if exact else 4, "end_tick": None if exact else 8})
        basis = {"basis": "world_authored_canon", "source_id": self.source}
        self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": self.opening,
            "entry_id": self.holder, "field": "resource_amount", "qualifier_id": self.resource, "value": "10",
            "declaration": "value", "persistence": "standing", "end_assertion_id": prior})
        self.apply({**basis, "op": "record_history_coverage", "entry_id": self.holder, "field": "resource_amount",
            "qualifier_id": self.resource, "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
            "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 10}})
        WikiLearnedAbility.objects.create(character_id=self.holder, ability_id=self.ability, learned_at=0)
        self.bindings = {"holder": {"id": self.holder, "kind": "character"}}

    def compute(self, definition):
        return compute_working_frame(self.world, self.owner.pk, definition, self.bindings, 7, self.edit, {})

    @override_settings(WIKI_POSITION_WRITES=True)
    def test_captured_route_replays_without_canonical_geometry_after_edited_connection(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus(exact=True)
            self.origin, self.destination = self.entry("Court"), self.entry("Hall")
            self.fact(self.holder, "located_in", self.origin)
            route, position = action_fixtures.ActionCompositionTests.crossing(self)
            self.apply({**position, "tick": 7})
            definition = self.definition(self.cost("6"), action_fixtures.ActionCompositionTests.leg(self, route))
            result, captured = self.compute(definition)
            self.assertTrue(result["allowed"], result["code"])
            self.assertEqual(result["effects"][1]["arguments"]["arrival_x"]["decimal"], "75")
            self.apply({**route, "until_tick": 7})
            with self.assertNumQueries(0):
                self.assertEqual(replay_working_frame(captured), (result, captured))
            self.assertEqual(self.evaluate(definition, tick=7)[1], "CONNECTION_INACTIVE")

    def test_exact_occurrence_balance_is_used_and_pure_replay_keeps_it_after_correction(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus(exact=True)
            definition = self.definition(self.cost("6"))
            before = (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count())
            result, captured = self.compute(definition)
            self.assertTrue(result["allowed"])
            self.assertEqual((result["effects"][0]["arguments"]["before"]["decimal"], result["effects"][0]["arguments"]["after"]["decimal"]), ("10", "4"))
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()))
            self.assertEqual(self.evaluate(definition, tick=7)[3], result["effects"])
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Reserve increase", "date_precision": "exact", "tick": 9,
                "start_tick": None, "end_tick": None})
            with self.assertNumQueries(0):
                self.assertEqual(replay_working_frame(captured), (result, captured))
            self.assertFalse(self.compute(definition)[0]["allowed"])

    def test_invariant_debit_retains_paired_balances_and_later_cost_uses_the_same_case(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            result, captured = self.compute(self.definition(self.cost("4")))
            self.assertTrue(result["allowed"])
            arguments = result["effects"][0]["arguments"]
            self.assertEqual(arguments["delta"]["decimal"], "-4")
            self.assertEqual((arguments["before"]["kind"], arguments["after"]["kind"]), ("unknown", "unknown"))
            pairs = {(case["effects"][0]["arguments"]["before"]["decimal"], case["effects"][0]["arguments"]["after"]["decimal"])
                for case in (json.loads(row["value_json"]) for row in captured["regions"])}
            self.assertEqual(pairs, {("5", "1"), ("10", "6")})
            result, captured = self.compute(self.definition(self.cost("4"), self.cost("3")))
            self.assertIsNone(result["allowed"])
            self.assertEqual(result["effects"], [])
            self.assertEqual({json.loads(row["value_json"])["allowed"] for row in captured["regions"]}, {False, True})

    def test_different_successful_bundles_are_conditional_not_a_common_debit_prefix(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            condition = call("O03.GE", self.read(), quantity("5", self.resource))
            result, captured = self.compute(self.definition(self.cost("1"), call("O15", condition,
                call("O23", self.cost("2")), call("O23", self.cost("3")))))
            self.assertTrue(result["allowed"])
            self.assertEqual(result["effects"], [])
            self.assertIn("CONDITIONAL_PROPOSAL_BUNDLES", {row["code"] for row in result["reasons"]})
            self.assertTrue(all(len(json.loads(row["value_json"])["effects"]) == 2 for row in captured["regions"]))

    def test_acquisition_and_payment_share_the_same_occurrence_instead_of_cross_joining_values(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            self.trait = self.entry("Qualification", "trait")
            prior = self.apply({"op": "record_fact", "entry_id": self.holder, "field": "actual_rating",
                "qualifier_id": self.trait, "value": "10", "from_tick": 0})
            basis = {"basis": "world_authored_canon", "source_id": self.source}
            self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": self.opening,
                "entry_id": self.holder, "field": "actual_rating", "qualifier_id": self.trait, "value": "5",
                "declaration": "value", "persistence": "standing", "end_assertion_id": prior})
            self.apply({**basis, "op": "record_history_coverage", "entry_id": self.holder, "field": "actual_rating",
                "qualifier_id": self.trait, "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 10}})
            WikiLearnedAbility.objects.filter(character_id=self.holder, ability_id=self.ability).update(learned_at=7)
            self.apply({"op": "save_definition_revision", "version": 1, "supersedes": None,
                "definition": fixtures.TemporalGrantTests.definition(self, "acquisition"), "policy": "flag"})
            result, captured = self.compute(self.definition(self.cost("6")))
            self.assertFalse(result["allowed"])
            self.assertEqual(result["effects"], [])
            self.assertEqual({json.loads(row["value_json"])["allowed"] for row in captured["regions"]}, {False})
            self.assertEqual(self.evaluate(self.definition(self.cost("6")), tick=7)[0], False)
            # Acquisition at 0 and the use at 7 share event identities but
            # must retain different query points in the joined graph.
            WikiLearnedAbility.objects.filter(character_id=self.holder, ability_id=self.ability).update(learned_at=0)
            result, captured = self.compute(self.definition(self.cost("4")))
            self.assertTrue(result["allowed"])

    def test_move_keeps_a_common_destination_and_unknown_inferred_origin(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            court, hall, garden = [self.entry(name) for name in ("Court", "Hall", "Garden")]
            prior = self.apply({"op": "record_fact", "entry_id": self.holder, "field": "located_in", "value": court, "from_tick": 0})
            basis = {"basis": "world_authored_canon", "source_id": self.source}
            self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": self.opening,
                "entry_id": self.holder, "field": "located_in", "qualifier_id": None, "value": hall,
                "declaration": "value", "persistence": "standing", "end_assertion_id": prior})
            self.apply({**basis, "op": "record_history_coverage", "entry_id": self.holder, "field": "located_in", "qualifier_id": None,
                "selection": "slot", "scope": "all_producers", "initial_state_complete": False,
                "from": {"kind": "event", "event_id": self.opening}, "through": {"kind": "tick", "tick": 10}})
            move = call("O21", destination=ref("place", garden))
            result, captured = self.compute(self.definition(move))
            self.assertTrue(result["allowed"])
            self.assertEqual(result["effects"][0]["arguments"]["origin"]["kind"], "unknown")
            self.assertEqual(result["effects"][0]["arguments"]["destination"]["ref"]["id"], garden)
            self.assertEqual({json.loads(row["value_json"])["effects"][0]["arguments"]["origin"]["ref"]["id"] for row in captured["regions"]}, {court, hall})

    def test_varying_required_debit_is_conditional_while_named_outputs_keep_known_components(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            result, captured = self.compute(self.definition(call("O16", resource=ref("resource", self.resource), amount=self.read())))
            self.assertTrue(result["allowed"])
            self.assertEqual(result["effects"], [])
            definition = {**self.definition(), "format_version": 2, "purpose": "mechanism", "entry": self.entry("Reserve reader", "process"),
                "expression": literal("boolean", value=True), "outputs": {"balance": self.read(), "fixed": quantity("7", "mark")}}
            result, captured = self.compute(definition)
            self.assertEqual(result["outputs"]["balance"]["kind"], "unknown")
            self.assertEqual(result["outputs"]["fixed"], {"kind": "quantity", "decimal": "7", "unit": "mark"})
            with self.assertNumQueries(0):
                self.assertEqual(replay_working_frame(captured), (result, captured))

    def test_real_child_uses_a_new_provider_while_old_retry_and_historical_artifact_remain_unchanged(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus(exact=True)
            request = self.request(self.definition(self.cost("6")), 7)
            digest = digest_json(request)
            key = str(uuid5(UUID(self.world), f"{self.owner.pk}:preview_rule:{digest}"))
            original = preview_rating_candidate(self.world, self.owner.pk, request, author_rating_profile=LEGACY_AUTHOR_FRAME_PROFILE)
            self.assertFalse(original["outcome"]["value"]["value"])
            old = WikiRuleWork.objects.create(wiki_id=self.world, principal_id=self.owner.pk, kind="preview_rule",
                source_edit=self.edit, expected_edit=self.edit, state="complete", payload={"request": request,
                    "preview_key": key, "preview_digest": digest, "profile": profile(worker=True), "process_profile": process_profile()})
            WikiRuleWorkChunk.objects.create(work=old, position=0, outputs=original)
            self.inline_preview_adapter.stop()
            before = self.edit, MutationReceipt.objects.count()
            response = self.http_preview(request)
            self.assertEqual(response.status_code, 200, response.json())
            result = response.json()
            self.assertTrue(result["outcome"]["value"]["value"])
            work = WikiRuleWork.objects.exclude(pk=old.pk).get(kind="preview_rule")
            self.assertEqual(work.payload["provider_profile"], AUTHOR_FRAME_PROFILE)
            self.assertEqual(work.process_attempts.order_by("generation").last().return_code, 0)
            self.assertEqual(self.http_preview(request, key).json(), original)
            path = self.path + "/rule-work/" + str(old.pk) + "/preview"
            self.assertEqual(self.browser.get(path).json()["code"], "PREVIEW_PROVIDER_CHANGED")
            self.assertEqual(self.browser.get(path, {"historical": "true"}).json(), original)
            capture = work.cursor["temporal"]["capture"]
            evidence_path = self.path + "/preview-histories/" + capture["id"]
            evidence = self.browser.get(evidence_path)
            self.assertEqual(evidence.status_code, 200, evidence.json())
            self.assertEqual(evidence.json()["cases"][0]["result"]["effects"][0]["arguments"]["before"]["decimal"], "10")
            self.assertEqual(self.browser.get(self.path + "/preview-histories/" + str(uuid4())).status_code, 404)
            from .models import WorldAccess
            from .tests import provision
            peer = provision("frame-peer")
            WorldAccess.objects.create(world_id=self.world, account=peer, role=WorldAccess.Role.EDITOR, enabled=True, capabilities=[])
            peer_browser, unused_token = self.sign_in(peer)
            self.assertEqual(peer_browser.get(evidence_path).status_code, 404)
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter, MutationReceipt.objects.count()))
            self.apply({"op": "edit_event", "event_id": self.opening, "name": "Reserve increase", "date_precision": "exact", "tick": 9,
                "start_tick": None, "end_tick": None})
            self.assertEqual(self.browser.get(evidence_path).json()["code"], "STALE_WIKI")
            self.assertEqual(self.browser.get(evidence_path, {"historical": "true"}).json(), evidence.json())

    def test_captured_field_prefix_resumes_without_requerying_completed_inputs(self):
        from .wiki_temporal_work import TemporalContinuation, continuing_temporal
        from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, work_budget
        from .wiki_temporal_inventory import read_author_inherited_temporal_slot
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            definition = self.definition(self.cost("4"))
            # Stop after the captured balance, while metadata is still missing.
            from .wiki_temporal_frames import replay_working_frame as replay
            def interrupted(snapshot, **kwargs):
                if snapshot["reads"] and not snapshot["entries"]:
                    raise WorkBudgetExceeded("nodes")
                return replay(snapshot, **kwargs)
            with patch("cgs.worlds.wiki_temporal_frames.replay_working_frame", side_effect=interrupted):
                response = self.http_preview(self.request(definition, 7), str(uuid4()))
            self.assertEqual(response.status_code, 202, response.json())
            work = WikiRuleWork.objects.get(kind="preview_rule")
            retained = deepcopy(work.cursor)
            self.assertEqual(len(retained["temporal"]["inventory"]["reads"]), 1)
            self.assertNotIn("capture", retained["temporal"])
            self.assertEqual(self.browser.get(self.path + "/rule-work/" + str(work.pk) + "/preview").status_code, 202)
            work.refresh_from_db()
            self.assertEqual(work.cursor, retained)
            budget = WorkBudget(profile(worker=True))
            cache = TemporalContinuation(retained["temporal"], budget)
            with work_budget(budget), continuing_temporal(cache), patch(
                    "cgs.worlds.wiki_temporal_frames.read_author_inherited_temporal_slot", wraps=read_author_inherited_temporal_slot) as read:
                result, captured = self.compute(definition)
            self.assertTrue(result["allowed"])
            self.assertEqual(read.call_count, 0)
            self.assertEqual(captured["reads"], retained["temporal"]["inventory"]["reads"])

    def test_history_case_paging_is_read_only_and_keeps_typed_sources(self):
        from .wiki_rule_wire import rule_validator
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            request = self.request(self.definition(self.cost("4")), 7)
            response = self.http_preview(request)
            self.assertEqual(response.status_code, 200, response.json())
            result = response.json()
            self.assertTrue(rule_validator("Result").is_valid(result), result)
            refs = {row["id"]: row["kind"] for row in result["visible_dependencies"]}
            self.assertEqual(refs[self.opening], "occurrence")
            self.assertEqual(refs[self.source], "source")
            self.assertIn("history_coverage", refs.values())
            work = WikiRuleWork.objects.get(kind="preview_rule")
            retained = deepcopy(work.cursor)
            path = self.path + "/preview-histories/" + retained["temporal"]["capture"]["id"]
            first = self.browser.get(path, {"limit": 1}).json()
            second = self.browser.get(path, {"limit": 1, "offset": first["next_offset"]}).json()
            self.assertEqual((first["total_cases"], len(first["cases"]), second["next_offset"]), (2, 1, None))
            pairs = {(row["result"]["effects"][0]["arguments"]["before"]["decimal"], row["result"]["effects"][0]["arguments"]["after"]["decimal"])
                for page in (first, second) for row in page["cases"]}
            self.assertEqual(pairs, {("5", "1"), ("10", "6")})
            self.assertEqual([row["name"] for row in first["events"]], ["Reserve increase"])
            self.assertEqual(self.browser.get(path, {"limit": 11}).status_code, 400)
            work.refresh_from_db()
            self.assertEqual(work.cursor, retained)

    def test_whole_inherited_collection_needs_closure_beyond_its_enumerated_members(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            old_part, new_part, tail = [self.entry(name, "body_part") for name in ("Old hand", "New hand", "Tail")]
            prior = self.apply({"op": "record_fact", "entry_id": self.holder, "field": "anatomy", "value": old_part, "from_tick": 0})
            basis = {"basis": "world_authored_canon", "source_id": self.source}
            self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": self.opening,
                "entry_id": self.holder, "field": "anatomy", "qualifier_id": None, "value": old_part,
                "declaration": "end", "persistence": "standing", "end_assertion_id": prior})
            self.apply({**basis, "op": "record_canonical_history", "intent": "canonical_history", "event_id": self.opening,
                "entry_id": self.holder, "field": "anatomy", "qualifier_id": None, "value": new_part,
                "declaration": "member", "persistence": "standing"})
            for field in ("anatomy", "character_class", "species", "extra_class"):
                self.apply({**basis, "op": "record_history_coverage", "entry_id": self.holder, "field": field, "qualifier_id": None,
                    "selection": "collection" if field in ("anatomy", "extra_class") else "slot", "scope": "all_producers", "initial_state_complete": True,
                    "from": {"kind": "tick", "tick": 0}, "through": {"kind": "tick", "tick": 10}})
            definition = self.definition(call("O19", source=role(), target=ref("body_part", tail), relation=literal("text", value="anatomy")))
            result, captured = self.compute(definition)
            self.assertTrue(result["allowed"])
            self.assertEqual(result["effects"][0]["arguments"]["target"]["ref"]["id"], tail)
            # Losing whole-collection coverage cannot turn the finite inventory
            # into proof that every unlisted inherited member is absent.
            altered = deepcopy(captured)
            for row in altered["reads"].values():
                if row["kind"] == "collection":
                    for inventory in row["snapshot"]["captures"]:
                        inventory["coverages"] = []
            replayed, unused = replay_working_frame(altered)
            self.assertIsNone(replayed["allowed"])
            self.assertEqual(replayed["effects"], [])

    def test_unpinned_pending_use_and_mechanism_keep_numeric_executors_and_unknown_cursors_are_preserved(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus(exact=True)
            use = self.definition(self.cost("6"))
            mechanism = {**self.definition(), "format_version": 2, "purpose": "mechanism", "entry": self.entry("Reserve reader", "process"),
                "expression": literal("boolean", value=True), "outputs": {"balance": self.read()}}
            for definition in (use, mechanism):
                request = self.request(definition, 7)
                if definition["purpose"] == "mechanism":
                    request["subject"] = {"id": definition["entry"], "kind": "process"}
                digest, key = digest_json(request), str(uuid4())
                original = preview_rating_candidate(self.world, self.owner.pk, request, author_rating_profile=LEGACY_AUTHOR_FRAME_PROFILE)
                work = WikiRuleWork.objects.create(wiki_id=self.world, principal_id=self.owner.pk, kind="preview_rule",
                    source_edit=self.edit, expected_edit=self.edit, cursor={"checks": 3}, processed=3,
                    payload={"request": request, "preview_key": key, "preview_digest": digest,
                        "profile": profile(worker=True), "process_profile": process_profile()})
                response = self.http_preview(request, key)
                self.assertEqual(response.status_code, 200, response.json())
                self.assertEqual(response.json()["outcome"], original["outcome"])
                self.assertEqual(response.json()["effects"], original["effects"])
                self.assertEqual([row["code"] for row in response.json()["reasons"]], [row["code"] for row in original["reasons"]])
                work.refresh_from_db()
                self.assertEqual(work.payload["provider_profile"], LEGACY_AUTHOR_FRAME_PROFILE)
                self.assertEqual(work.payload["legacy_provider_adoption"], 1)
                self.assertGreaterEqual(work.processed, 3)
                cursor, key = {"checks": 4, "temporal": {"version": 1, "input": "unknown-earlier-frame", "prefix": [1, 2]}}, str(uuid4())
                unknown = WikiRuleWork.objects.create(wiki_id=self.world, principal_id=self.owner.pk, kind="preview_rule",
                    source_edit=self.edit, expected_edit=self.edit, cursor=cursor, processed=4,
                    payload={"request": request, "preview_key": key, "preview_digest": digest,
                        "profile": profile(worker=True), "process_profile": process_profile()})
                response = self.http_preview(request, key)
                self.assertEqual(response.status_code, 409, response.json())
                self.assertEqual(response.json()["code"], "PREVIEW_PROVIDER_UNAVAILABLE")
                unknown.refresh_from_db()
                self.assertEqual(unknown.cursor, cursor)
                self.assertEqual(unknown.state, "pending")

    def test_one_unsupported_calculation_case_has_no_complete_effects_or_invented_outcome(self):
        from .wiki_rule_wire import rule_validator
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            self.corpus()
            condition = call("O03.GE", self.read(), quantity("10", self.resource))
            amount = call("O15", condition, call("O12", quantity("1", self.resource), quantity("0", "scalar")), quantity("1", self.resource))
            use = self.definition(call("O16", resource=ref("resource", self.resource), amount=amount))
            mechanism = {**self.definition(), "format_version": 2, "purpose": "mechanism", "entry": self.entry("Conditional calculation", "process"),
                "expression": literal("boolean", value=True), "outputs": {"reading": amount}}
            for definition in (use, mechanism):
                request = self.request(definition, 7)
                if definition["purpose"] == "mechanism":
                    request["subject"] = {"id": definition["entry"], "kind": "process"}
                result = preview_rating_candidate(self.world, self.owner.pk, request)
                self.assertEqual(result["computation"], "unsupported")
                self.assertIsNone(result["outcome"])
                self.assertEqual(result["effects"], [])
                self.assertTrue(rule_validator("Result").is_valid(result), result)
                self.assertIn("UNSUPPORTED_WORKING_HISTORY", {row["code"] for row in result["reasons"]})
