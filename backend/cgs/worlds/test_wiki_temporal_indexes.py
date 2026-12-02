"""Selective canonical temporal subscriptions must retain missing-input wakeups."""
from copy import deepcopy
from unittest.mock import patch
from django.db import connection
from django.test import TransactionTestCase, override_settings
from . import test_wiki_temporal_responses as response_fixtures
from . import test_wiki_temporal_grants as grant_fixtures
from . import test_wiki_temporal_expressions as expression_fixtures
from . import test_wiki_index_process as index_fixtures
from .models import WikiResponseEvaluation, WikiAnalysisContext
from .test_wiki_expressions import call, literal, quantity
from .wiki_temporal_dependencies import TEMPORAL_INDEX_MARKER
from .wiki_temporal_responses import compute_response_question
from .wiki_responses import preview_shared_response
from .wiki_temporal_runtime import retire_runtime_logins


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class TemporalIndexTests(TransactionTestCase):
    setUp = response_fixtures.TemporalResponseTests.setUp
    sign_in = response_fixtures.TemporalResponseTests.sign_in
    post = response_fixtures.TemporalResponseTests.post
    apply = response_fixtures.TemporalResponseTests.apply
    entry = response_fixtures.TemporalResponseTests.entry
    fact = response_fixtures.TemporalResponseTests.fact
    declare = response_fixtures.TemporalResponseTests.declare
    ref = response_fixtures.TemporalResponseTests.ref
    property = response_fixtures.TemporalResponseTests.property
    value = response_fixtures.TemporalResponseTests.value
    setup_response = response_fixtures.TemporalResponseTests.setup_response
    departure = response_fixtures.TemporalResponseTests.departure
    response_request = response_fixtures.TemporalResponseTests.response_request
    runtime = response_fixtures.TemporalResponseTests.runtime
    finish_index = index_fixtures.IndexProcessTests.finish

    def test_unrelated_label_skips_temporal_response_and_relevant_date_rechecks_same_identity(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            self.departure()
            identity = self.apply({'op': 'record_response_evidence', **self.response_request()})
            original = WikiResponseEvaluation.objects.get(pk=identity)
            artifact = deepcopy(original.result)
            with patch('cgs.worlds.wiki_temporal_responses.compute_response_question', wraps=compute_response_question) as compute:
                self.apply({'op': 'rename_entry', 'entry_id': self.screen, 'name': 'Unrelated screen label'})
            self.assertEqual(compute.call_count, 0, 'An unrelated label must not recompute the captured exposure question.')
            with patch('cgs.worlds.wiki_temporal_responses.compute_response_question', wraps=compute_response_question) as compute:
                self.apply({'op': 'edit_event', 'event_id': self.departed, 'name': 'Tile departure', 'date_precision': 'exact',
                    'tick': 9, 'start_tick': None, 'end_tick': None})
            self.assertEqual(compute.call_count, 1)
            current = WikiResponseEvaluation.objects.filter(check_id=original.check_id).latest('source_edit')
            self.assertNotEqual(current.pk, original.pk)
            self.assertIn(self.tile, {row['receiver']['id'] for row in current.result['contacts']})
            original.refresh_from_db()
            self.assertEqual(original.result, artifact)

    def test_missing_position_wakes_when_its_first_fact_is_added(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            self.setup_response()
            self.declare(self.tile, 'interception', call('O24', emitter=self.ref(self.fireball, 'ability'),
                stimulus=self.ref(self.stimulus, 'stimulus'), receiver=self.ref(self.screen, 'item'),
                amount=quantity('2', self.stimulus), order=quantity('0', 'scalar'), profile=literal('text', value='one_hop')))
            identity = self.apply({'op': 'record_response_evidence', **self.response_request()})
            original = WikiResponseEvaluation.objects.get(pk=identity)
            self.assertEqual(original.result['result']['outcome']['value']['kind'], 'unknown')
            self.assertTrue(WikiAnalysisContext.objects.get(consumer='response', identity=original.check_id)
                .dependencies.filter(key=TEMPORAL_INDEX_MARKER).exists())
            self.fact(self.screen, 'located_in', self.zone)
            current = WikiResponseEvaluation.objects.filter(check_id=original.check_id).latest('source_edit')
            self.assertNotEqual(current.pk, original.pk)
            self.assertEqual(current.result['result']['outcome']['value'], {'kind': 'boolean', 'value': True})
            original.refresh_from_db()
            self.assertEqual(original.result['result']['effects'], [])

    def test_connected_order_and_its_old_endpoints_wake_while_unrelated_order_does_not(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            self.departure(exact=False)
            identity = self.apply({'op': 'record_response_evidence', **self.response_request()})
            original = WikiResponseEvaluation.objects.get(pk=identity)
            events = [self.apply({'op': 'record_event', 'name': name, 'date_precision': 'exact', 'tick': tick})
                for name, tick in [('Unrelated first', 0), ('Unrelated second', 1), ('Exposure reference', 7)]]
            with patch('cgs.worlds.wiki_temporal_responses.compute_response_question', wraps=compute_response_question) as compute:
                self.apply({'op': 'record_event_order', 'before_id': events[0], 'after_id': events[1],
                    'source_id': self.source, 'basis': 'world_authored_canon'})
            self.assertEqual(compute.call_count, 0)
            with patch('cgs.worlds.wiki_temporal_responses.compute_response_question', wraps=compute_response_question) as compute:
                order = self.apply({'op': 'record_event_order', 'before_id': self.departed, 'after_id': events[2],
                    'source_id': self.source, 'basis': 'world_authored_canon'})
            self.assertEqual(compute.call_count, 1)
            current = WikiResponseEvaluation.objects.filter(check_id=original.check_id).latest('source_edit')
            self.assertEqual(current.result['result']['outcome']['value'], {'kind': 'boolean', 'value': True})
            self.assertNotIn(self.tile, {row['receiver']['id'] for row in current.result['contacts']})
            with patch('cgs.worlds.wiki_temporal_responses.compute_response_question', wraps=compute_response_question) as compute:
                self.apply({'op': 'record_event_order', 'revision_id': order, 'before_id': events[0], 'after_id': events[1],
                    'source_id': self.source, 'basis': 'world_authored_canon'})
            self.assertEqual(compute.call_count, 1)
            reopened = WikiResponseEvaluation.objects.filter(check_id=original.check_id).latest('source_edit')
            self.assertEqual(reopened.result['result']['outcome']['value']['kind'], 'unknown')
            self.assertEqual(len(reopened.temporal_proofs.get().snapshot['regions']), 2)

    def test_unmarked_older_context_keeps_its_conservative_date_order_fallback(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            self.departure()
            identity = self.apply({'op': 'record_response_evidence', **self.response_request()})
            original = WikiResponseEvaluation.objects.get(pk=identity)
            events = [self.apply({'op': 'record_event', 'name': 'Independent '+str(tick), 'date_precision': 'exact', 'tick': tick})
                for tick in (0, 1)]
            context = WikiAnalysisContext.objects.filter(consumer='response', identity=original.check_id).latest('source_edit')
            context.dependencies.filter(key=TEMPORAL_INDEX_MARKER).delete()
            # The delivered older temporal response compiler retained '*'.
            from .models import WikiAnalysisDependency
            WikiAnalysisDependency.objects.create(context=context, wiki_id=self.world, key='*', from_tick=0)
            with patch('cgs.worlds.wiki_temporal_responses.compute_response_question', wraps=compute_response_question) as compute:
                self.apply({'op': 'record_event_order', 'before_id': events[0], 'after_id': events[1],
                    'source_id': self.source, 'basis': 'world_authored_canon'})
            self.assertEqual(compute.call_count, 1)
            current_context = WikiAnalysisContext.objects.filter(consumer='response', identity=original.check_id).order_by('-source_edit').first()
            self.assertTrue(current_context.dependencies.filter(key=TEMPORAL_INDEX_MARKER).exists())

    def test_exhausted_potential_inventory_cannot_publish_a_precise_marker(self):
        from .wiki_analysis_indexes import compute_dependencies
        from .wiki_temporal import TemporalProfileExceeded
        from .models import WikiWorld
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            self.departure()
            identity = self.apply({'op': 'record_response_evidence', **self.response_request()})
            record = WikiResponseEvaluation.objects.get(pk=identity)
            with patch('cgs.worlds.wiki_temporal_dependencies.capture_temporal_position_graph',
                    side_effect=TemporalProfileExceeded('test connected graph boundary')):
                dependencies = compute_dependencies(WikiWorld.objects.get(pk=self.world), 'response', record)
            self.assertEqual(dependencies.rows, {('*', None, 0, None)})
            self.assertIn('test connected graph boundary', dependencies.fallback_reason)

    def test_real_rebuild_resumes_a_conservative_private_prefix_with_new_marked_contexts(self):
        from .models import WikiAnalysisDependency, WikiRuleWork, WikiWorld, MutationReceipt
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            self.departure()
            for unused in range(2):
                self.apply({'op': 'record_response_evidence', **self.response_request()})
            before = self.edit, list(WikiResponseEvaluation.objects.order_by('pk').values_list('pk', 'result'))
            self.inline_work_adapter.stop()
            self.inline_index_adapter.stop()
            with override_settings(WIKI_WORK_CHECKS=1):
                first = self.post({'op': 'rebuild_analysis_indexes'})
            self.assertEqual(first.status_code, 200, first.json())
            work = WikiRuleWork.objects.get(pk=first.json()['record_id'])
            self.assertEqual((work.state, work.processed), ('pending', 1))
            context = WikiAnalysisContext.all_objects.get(publication=work)
            rows = WikiAnalysisDependency.all_objects.filter(context=context)
            rows.filter(key=TEMPORAL_INDEX_MARKER).delete()
            rows.filter(key__startswith='temporal:event:').delete()
            WikiAnalysisDependency.all_objects.create(context=context, wiki_id=self.world, key='*', from_tick=0)
            prefix = list(rows.order_by('pk').values())
            receipt = MutationReceipt.objects.get(pk=first.json()['receipt_id'])
            receipt_before = deepcopy((receipt.input_digest, receipt.response_status, receipt.result))
            self.finish_index(work)
            self.assertEqual(list(rows.order_by('pk').values()), prefix)
            self.assertTrue(WikiAnalysisDependency.objects.filter(wiki_id=self.world, key=TEMPORAL_INDEX_MARKER).exists())
            receipt.refresh_from_db()
            self.assertEqual((receipt.input_digest, receipt.response_status, receipt.result), receipt_before)
            self.assertEqual(before, (WikiWorld.objects.get(pk=self.world).edit_counter,
                list(WikiResponseEvaluation.objects.order_by('pk').values_list('pk', 'result'))))
            self.assertTrue(all(attempt.return_code == 0 for attempt in work.process_attempts.all()))

    def test_date_finding_scope_keeps_an_independent_history_outside_the_refresh(self):
        from .wiki_writes import _refresh_findings
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            self.departure()
            panel = self.entry('Independent panel', 'item')
            prior = self.fact(panel, 'status', 'Closed')
            opening = self.apply({'op': 'record_event', 'name': 'Independent opening', 'date_precision': 'exact', 'tick': 3})
            basis = {'source_id': self.source, 'basis': 'world_authored_canon'}
            self.apply({'op': 'record_canonical_history', 'intent': 'canonical_history', 'event_id': opening,
                'entry_id': panel, 'field': 'status', 'value': 'Open', 'declaration': 'value', 'persistence': 'standing',
                'end_assertion_id': prior, **basis})
            with patch('cgs.worlds.wiki_writes._refresh_findings', wraps=_refresh_findings) as refresh:
                self.apply({'op': 'edit_event', 'event_id': self.departed, 'name': 'Tile departure', 'date_precision': 'exact',
                    'tick': 9, 'start_tick': None, 'end_tick': None})
            affected = {(str(identity), field) for identity, field in refresh.call_args.args[0]}
            self.assertIn((self.tile, 'located_in'), affected)
            self.assertNotIn((panel, 'status'), affected)

    def test_future_first_zone_fact_wakes_the_previously_unlisted_subject_scope(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            self.departure()
            identity = self.apply({'op': 'record_response_evidence', **self.response_request()})
            original = WikiResponseEvaluation.objects.get(pk=identity)
            visitor = self.entry('Later visitor', 'person')
            self.value(visitor, self.sensitivity, '1')
            self.value(visitor, self.warmth, '0')
            self.fact(visitor, 'located_in', self.zone, start=9)
            current = WikiResponseEvaluation.objects.filter(check_id=original.check_id).latest('source_edit')
            self.assertNotEqual(current.pk, original.pk)
            self.assertEqual(current.result['result']['outcome']['value']['kind'], 'unknown')
            self.assertEqual(current.result['result']['effects'], [])
            self.assertIn(visitor, {row['subject']['id'] for row in current.result['position_assessments']})
            original.refresh_from_db()
            self.assertEqual(original.result['result']['outcome']['value'], {'kind': 'boolean', 'value': True})

    def test_incremental_two_ability_results_equal_full_recomputation_after_each_edit(self):
        from .models import WikiPropertyValue
        def normalized(resource):
            result = deepcopy(dict(resource))
            result['result']['frame']['source_edit'] = 0
            if 'temporal_history' in result:
                result['temporal_history'].pop('id')
                result['temporal_history'].pop('kind')
            return result
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            self.departure(exact=False)
            checks = []
            for ability in (self.fireball, self.beam):
                identity = self.apply({'op': 'record_response_evidence', **self.response_request(),
                    'emission_revision': self.emissions[ability][0]})
                checks.append(WikiResponseEvaluation.objects.get(pk=identity).check_id)
            changes = [({'op': 'rename_entry', 'entry_id': self.screen, 'name': 'Separate screen'}, 0)]
            changes.extend(({'op': 'edit_event', 'event_id': self.departed, 'name': 'Tile departure',
                'date_precision': 'exact', 'tick': tick, 'start_tick': None, 'end_tick': None}, 1) for tick in (2, 9))
            for command, expected in changes:
                with patch('cgs.worlds.wiki_responses.preview_shared_response', wraps=preview_shared_response) as compute:
                    self.apply(command)
                self.assertEqual(compute.call_count, expected)
                for identity in checks:
                    stored = WikiResponseEvaluation.objects.filter(check_id=identity).latest('source_edit')
                    full = preview_shared_response(self.world, self.owner.pk, stored.emission_id,
                        stored.targets, stored.tick, self.edit, stored.invocation_id)
                    self.assertEqual(normalized(stored.result), normalized(full))
            prior = WikiPropertyValue.objects.get(subject_id=self.tile, property_id=self.sensitivity)
            with patch('cgs.worlds.wiki_responses.preview_shared_response', wraps=preview_shared_response) as compute:
                self.value(self.tile, self.sensitivity, '0.25', supersedes=str(prior.pk))
            self.assertEqual(compute.call_count, 2)
            for identity in checks:
                stored = WikiResponseEvaluation.objects.filter(check_id=identity).latest('source_edit')
                full = preview_shared_response(self.world, self.owner.pk, stored.emission_id,
                    stored.targets, stored.tick, self.edit, stored.invocation_id)
                self.assertEqual(normalized(stored.result), normalized(full))


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class TemporalGrantIndexTests(TransactionTestCase):
    setUp = grant_fixtures.TemporalGrantTests.setUp
    sign_in = grant_fixtures.TemporalGrantTests.sign_in
    post = grant_fixtures.TemporalGrantTests.post
    apply = grant_fixtures.TemporalGrantTests.apply
    entry = grant_fixtures.TemporalGrantTests.entry
    fact = grant_fixtures.TemporalGrantTests.fact
    definition = grant_fixtures.TemporalGrantTests.definition
    grant = grant_fixtures.TemporalGrantTests.grant
    corpus = grant_fixtures.TemporalGrantTests.corpus
    runtime = grant_fixtures.TemporalGrantTests.runtime

    def test_missing_rating_and_connected_order_remain_subscribed_without_unrelated_order_work(self):
        from .wiki_temporal_grants import compute_grant_question
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            self.corpus()
            other = self.entry('Control', 'trait')
            grant = self.grant(self.definition('acquisition', [self.trait, other]), 7)
            first = grant.evaluations.latest('source_edit')
            context = WikiAnalysisContext.objects.filter(consumer='acquisition', identity=grant.pk).latest('source_edit')
            self.assertTrue(context.dependencies.filter(key=TEMPORAL_INDEX_MARKER).exists(), context.fallback_reason)
            self.fact(self.holder, 'actual_rating', '10', qualifier_id=other)
            self.assertNotEqual(grant.evaluations.latest('source_edit').pk, first.pk)
            events = [self.apply({'op': 'record_event', 'name': 'Index reference '+str(tick), 'date_precision': 'exact', 'tick': tick})
                for tick in (0, 1, 7)]
            with patch('cgs.worlds.wiki_temporal_grants.compute_grant_question', wraps=compute_grant_question) as compute:
                self.apply({'op': 'record_event_order', 'before_id': events[0], 'after_id': events[1], **self.basis})
            self.assertEqual(compute.call_count, 0)
            with patch('cgs.worlds.wiki_temporal_grants.compute_grant_question', wraps=compute_grant_question) as compute:
                self.apply({'op': 'record_event_order', 'before_id': self.opening, 'after_id': events[2], **self.basis})
            self.assertEqual(compute.call_count, 1)
            self.assertEqual(grant.evaluations.latest('source_edit').status, 'passed')
            first.refresh_from_db()
            self.assertEqual(first.status, 'unresolved')

    def test_coverage_endpoint_without_positive_rating_still_rechecks_captured_evidence(self):
        from .wiki_temporal_grants import compute_grant_question
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            self.corpus()
            other = self.entry('Empty register trait', 'trait')
            ending = self.apply({'op': 'record_event', 'name': 'Register end', 'date_precision': 'exact', 'tick': 10})
            self.apply({'op': 'record_history_coverage', 'entry_id': self.holder, 'field': 'actual_rating',
                'qualifier_id': other, 'selection': 'slot', 'scope': 'all_producers', 'initial_state_complete': True,
                'from': {'kind': 'tick', 'tick': 0}, 'through': {'kind': 'event', 'event_id': ending}, **self.basis})
            grant = self.grant(self.definition('acquisition', [self.trait, other]), 7)
            first = grant.evaluations.latest('source_edit')
            original = deepcopy(first.temporal_proof.snapshot)
            with patch('cgs.worlds.wiki_temporal_grants.compute_grant_question', wraps=compute_grant_question) as compute:
                self.apply({'op': 'edit_event', 'event_id': ending, 'name': 'Register end', 'date_precision': 'exact', 'tick': 6})
            self.assertEqual(compute.call_count, 1)
            self.assertNotEqual(grant.evaluations.latest('source_edit').pk, first.pk)
            first.temporal_proof.refresh_from_db()
            self.assertEqual(first.temporal_proof.snapshot, original)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class TemporalOccurrenceIndexTests(TransactionTestCase):
    setUp = expression_fixtures.TemporalExpressionTests.setUp
    sign_in = expression_fixtures.TemporalExpressionTests.sign_in
    post = expression_fixtures.TemporalExpressionTests.post
    apply = expression_fixtures.TemporalExpressionTests.apply
    entry = expression_fixtures.TemporalExpressionTests.entry
    fact = expression_fixtures.TemporalExpressionTests.fact
    corpus = expression_fixtures.TemporalExpressionTests.corpus
    request = expression_fixtures.TemporalExpressionTests.request

    def test_occurrence_context_is_marked_and_unrelated_label_does_not_evaluate_it(self):
        from .models import WikiRuleEvaluation
        from .wiki_operational_rules import _save_check
        self.corpus()
        request = self.request()
        revision = self.apply({'op': 'save_definition_revision', 'version': 1, 'supersedes': None,
            'definition': request['definition']['definition'], 'policy': 'flag'})
        identity = self.apply({'op': 'record_rule_evaluation', 'revision_id': revision, 'subject_id': self.door,
            'occurrence_id': self.departure, 'bindings': request['bindings'], 'policy': 'strict'})
        record = WikiRuleEvaluation.objects.get(pk=identity)
        context = WikiAnalysisContext.objects.filter(consumer='operational', identity=record.check_id).latest('source_edit')
        self.assertTrue(context.dependencies.filter(key=TEMPORAL_INDEX_MARKER).exists(), context.fallback_reason)
        unrelated = self.entry('Unrelated place')
        with patch('cgs.worlds.wiki_operational_rules._save_check', wraps=_save_check) as evaluate:
            self.apply({'op': 'rename_entry', 'entry_id': unrelated, 'name': 'Separate place'})
        self.assertEqual(evaluate.call_count, 0)
        with patch('cgs.worlds.wiki_operational_rules._save_check', wraps=_save_check) as evaluate:
            self.apply({'op': 'edit_event', 'event_id': self.departure, 'name': 'Departure', 'date_precision': 'exact', 'tick': 0})
        self.assertEqual(evaluate.call_count, 1)
