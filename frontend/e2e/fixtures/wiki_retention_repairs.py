"""Guarded disposable native retention cases; preserve the existing owner login."""
import json, os
from copy import deepcopy
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from cgs.worlds.models import (MutationReceipt, WikiAbilityAssignment, WikiAssertion, WikiEvent, WikiLearnedAbility,
    WikiRetentionRepairApplication, WikiRuleWork, WikiWorld, World, WikiAssertionEventBoundary,
    WikiAppliedTransitionEnd, WikiGrantTemporalProof, WikiRuleEvaluation, WikiRepairApplication)
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_retention_repairs import RetentionRepairTests
from cgs.worlds.test_wiki_retention_source_repairs import RetentionSourceRepairTests
from cgs.worlds.test_wiki_inherited_source_repairs import InheritedSourceRepairTests
from cgs.worlds.test_wiki_coupled_source_repairs import CoupledSourceRepairTests
from cgs.worlds.test_wiki_root_source_repairs import RootSourceRepairTests
from cgs.worlds.test_wiki_actor_activation import ActorActivationTests
from cgs.worlds.test_wiki_action_composition import role, ref
from cgs.worlds.test_wiki_expressions import call, literal, quantity
from cgs.worlds.wiki_authority_knowledge import require_authority_knowledge
from cgs.worlds.wiki_preview_profiles import PREVIEW_RUNTIME_EPOCH

assert os.environ.get('CGS_E2E_ALLOW_FIXTURES') == '1'
assert PREVIEW_RUNTIME_EPOCH in ('author-knowledge-v16', 'author-knowledge-v22')
assert ('worlds', '0068_retention_repair_applications') in MigrationExecutor(connection).loader.applied_migrations
require_authority_knowledge()
username, password = os.environ['CGS_E2E_USERNAME'], os.environ['CGS_E2E_PASSWORD']
assert username.startswith('e2e-authority-')
owner = get_user_model().objects.get(username=username)
assert owner.check_password(password)
with connection.cursor() as cursor:
    cursor.execute('SELECT current_user,rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user')
    identity = cursor.fetchone()
    assert identity[0].endswith('_runtime_knowledge_' + PREVIEW_RUNTIME_EPOCH.split('-')[-1]) and not any(identity[1:])

def audit(data):
    world = World.objects.get(pk=data['world'], owner=owner)
    assert world.title.startswith('Continuing repairs ')
    grant = WikiLearnedAbility.objects.get(pk=data['grant'], character__wiki_id=world.pk)
    peer = WikiLearnedAbility.objects.get(pk=data['peer_grant'], character__wiki_id=world.pk) if data.get('peer_grant') else None
    return {'head': WikiWorld.objects.get(pk=world.pk).edit_counter,
        **({'route_work': [{'page': row.payload['request']['route_page'], 'id': str(row.pk), 'state': row.state}
             for row in WikiRuleWork.objects.filter(wiki_id=world.pk, principal=owner, kind='preview_repair_ranges')
             .order_by('created_at')]} if data.get('mode') == 'routes' else {}),
        **({'grant_repairs': list(WikiRepairApplication.objects.filter(base_evaluation__grant=grant).values())}
           if data.get('mode') == 'goals' else {}),
        'receipts': MutationReceipt.objects.filter(world=world).count(),
        'grant': WikiLearnedAbility.objects.filter(pk=grant.pk).values().get(),
        'acquisition': list(grant.evaluations.order_by('pk').values()),
        'retention': list(grant.retention_evaluations.order_by('pk').values()),
        'facts': list(WikiAssertion.objects.filter(entry__wiki_id=world.pk).order_by('pk').values()),
        'boundaries': list(WikiAssertionEventBoundary.objects.filter(assertion__entry__wiki_id=world.pk).order_by('pk').values()),
        'applied_ends': list(WikiAppliedTransitionEnd.objects.filter(assertion__entry__wiki_id=world.pk).order_by('pk').values()),
        'proofs': list(WikiGrantTemporalProof.objects.filter(grant=grant).order_by('pk').values()),
        'peer': None if peer is None else {'grant': WikiLearnedAbility.objects.filter(pk=peer.pk).values().get(),
            'acquisition': list(peer.evaluations.order_by('pk').values()), 'retention': list(peer.retention_evaluations.order_by('pk').values()),
            'proofs': list(WikiGrantTemporalProof.objects.filter(grant=peer).order_by('pk').values()),
            'applications': list(WikiRetentionRepairApplication.objects.filter(base_evaluation__grant=peer).order_by('source_edit').values())},
        'assignments': list(WikiAbilityAssignment.objects.filter(pk__in=data.get('assignments', [])).order_by('pk').values()),
        'operational': list(WikiRuleEvaluation.objects.filter(subject__wiki_id=world.pk).order_by('pk').values()),
        'events': list(WikiEvent.objects.filter(wiki_id=world.pk).order_by('pk').values(
            'id', 'name', 'tick', 'date_precision', 'start_tick', 'end_tick', 'ability_id', 'performed_by_id')),
        'applications': list(WikiRetentionRepairApplication.objects.filter(base_evaluation__grant=grant).order_by('source_edit').values()),
        'previews': [{'id': row.pk, 'payload': row.payload, 'output': row.chunks.get(position=0).outputs,
            'original_receipt_id': row.original_receipt_id,
            'attempts': list(row.process_attempts.values('pid', 'return_code', 'receipt_id'))}
            for row in WikiRuleWork.objects.filter(wiki_id=world.pk, principal=owner, kind='preview_repair_ranges',
                payload__request__assessment_kind='retention', chunks__position=0).order_by('created_at')]}

mode = os.environ['CGS_E2E_RETENTION_MODE']
if mode == 'audit':
    data = json.loads(os.environ['CGS_E2E_RETENTION_DATA'])
    print('CGS_RETENTION_REPAIR=' + json.dumps(audit(data), default=str), flush=True)
else:
    assert mode in ('goals', 'routes', 'finite', 'missing', 'followup', 'actor', 'source-single', 'source-pair', 'source-flag', 'source-actor', 'inherited-combined', 'inherited-flag', 'inherited-actor', 'inherited-coupled', 'source-root', 'source-root-preserve')
    title = 'Continuing repairs ' + mode + ' ' + uuid4().hex[:8]
    unused, created = create_world(owner.pk, uuid4(), title)
    fixture = ActorActivationTests() if mode in ('actor', 'source-actor', 'inherited-actor') else CoupledSourceRepairTests() if mode == 'inherited-coupled' else InheritedSourceRepairTests() if mode.startswith('inherited-') else RootSourceRepairTests() if mode == 'source-root-preserve' else RetentionSourceRepairTests() if mode.startswith('source-') else RetentionRepairTests()
    fixture.owner, fixture.world, fixture.edit = owner, created['world']['id'], 0
    fixture.path = f'/api/v1/worlds/{fixture.world}/wiki'
    fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST='localhost', headers={'X-CGS-Wiki-Read-Version': '10'})
    fixture.browser.force_login(owner)
    fixture.token = fixture.browser.get('/api/v1/session').json()['csrf_token']
    data = {'mode': mode, 'title': title, 'world': fixture.world, 'assignments': []}
    if mode in ('routes', 'goals'):
        from cgs.worlds.models import WikiRuleRevision
        from types import MethodType
        def settle(self, command):
            key = uuid4()
            for _ in range(64):
                response = self.post(command, expected=self.edit, key=key)
                self.assertIn(response.status_code, (200, 202), response.json())
                if response.status_code == 200:
                    self.edit = response.json()['edit_counter']
                    return response.json()['record_id']
            raise AssertionError('Route fixture did not settle')
        fixture.apply = MethodType(settle, fixture)
        ability, holder, _, trait, source, grant_id, _, _ = fixture._repair_fixture()
        if mode == 'goals':
            from cgs.worlds.test_wiki_repair_ranges import RepairRangeTests
            _, data['check'] = RepairRangeTests.constraint(fixture, holder, trait,
                call('O03.GE', RepairRangeTests.rating(fixture, trait), quantity('12', 'rating_level')),
                source, purpose='compliance', policy='flag')
        original = WikiRuleRevision.objects.get(family__entry_id=ability, definition__purpose='acquisition')
        for group in range(6 if mode == 'routes' else 0):
            definition = deepcopy(original.definition)
            definition['family'] = str(uuid4())
            definition['expression']['operator'] = 'O05'
            for index, node in enumerate(definition['expression']['args']):
                trait = fixture.entry(f'Route {group + 1} choice {index + 1}', 'trait')
                fixture.fact(holder, 'actual_rating', '5', qualifier_id=trait)
                node['args'][0]['bindings']['qualifier']['value']['ref']['id'] = trait
                node['args'][1]['value']['decimal'] = '10'
            fixture.apply({'op': 'save_definition_revision', 'version': 1, 'definition': definition, 'supersedes': None, 'policy': 'flag'})
        data.update(holder=holder, holder_name='Mira', source=source, grant=grant_id, ability=ability)
        data['before'] = audit(data)
        print('CGS_RETENTION_REPAIR=' + json.dumps(data, default=str), flush=True)
        raise SystemExit(0)
    if mode in ('actor', 'source-actor', 'inherited-actor'):
        fixture.setup_activation()
        fixture.award()
        trait = fixture.entry('Private continuing credential', 'trait', author_only=True)
        record_owner = fixture.entry('Private training class', 'class', author_only=True) if mode == 'inherited-actor' else fixture.holder
        if mode == 'inherited-actor':
            fixture.fact(fixture.holder, 'character_class', record_owner, author_only=True)
            for field, selection in [('actual_rating', 'slot'), ('character_class', 'slot'), ('species', 'slot'), ('extra_class', 'collection')]:
                fixture.apply({'op': 'record_history_coverage', 'basis': 'world_authored_canon', 'source_id': fixture.private,
                    'entry_id': fixture.holder, 'field': field, **({'qualifier_id': trait} if field == 'actual_rating' else {}),
                    'selection': selection, 'scope': 'all_producers', 'initial_state_complete': True,
                    'from': {'kind': 'tick', 'tick': 0}, 'through': {'kind': 'tick', 'tick': 10}})
        fact = fixture.fact(record_owner, 'actual_rating', '5', qualifier_id=trait, author_only=True)
        definition = deepcopy(fixture.definition)
        definition.update(family=str(uuid4()), purpose='retention', expression=call('O03.GE', call('O02',
            subject=role(), field=literal('text', value='actual_rating'), qualifier=ref('trait', trait)), quantity('10', 'rating_level')))
        if mode in ('source-actor', 'inherited-actor'):
            opening = fixture.apply({'op': 'record_event', 'name': 'Private training completion', 'date_precision': 'bounded',
                'tick': None, 'start_tick': 4, 'end_tick': 8})
            basis = {'basis': 'world_authored_canon', 'source_id': fixture.private}
            fixture.apply({**basis, 'op': 'record_canonical_history', 'intent': 'canonical_history', 'event_id': opening,
                'entry_id': record_owner, 'field': 'actual_rating', 'qualifier_id': trait, 'value': '10',
                'declaration': 'value', 'persistence': 'standing', 'end_assertion_id': fact})
            fixture.apply({**basis, 'op': 'record_history_coverage', 'entry_id': record_owner, 'field': 'actual_rating',
                'qualifier_id': trait, 'selection': 'slot', 'scope': 'all_producers', 'initial_state_complete': False,
                'from': {'kind': 'event', 'event_id': opening}, 'through': {'kind': 'tick', 'tick': 10}})
            definition['effective']['terms'].append({'kind': 'upper', 'tick': 11, 'inclusive': False})
        fixture.apply({'op': 'save_definition_revision', 'version': 1, 'definition': definition, 'supersedes': None, 'policy': 'flag'})
        assessment = fixture.teach_assessment(6)
        grant = fixture.grant
        data.update(holder=fixture.holder, holder_name='Mira', source=fixture.private, trait=trait, fact=fact,
            assessment=assessment, use_lesson=fixture.lesson, private=fixture.private, resource=fixture.resource, threshold='10')
        if mode == 'inherited-actor':
            data.update(record_owner=record_owner, record_owner_name='Private training class')
    elif mode.startswith('inherited-'):
        record_owner, fact, grants, peer_holder = fixture.class_case()
        grant = grants[0]
        if mode == 'inherited-coupled':
            fixture.constraint(fixture.holder, fixture.trait, call('O03.LE', fixture.rating(fixture.trait), quantity('15', 'rating_level')), fixture.source, tick=0)
            for tick in (1, 2):
                fixture.constraint(peer_holder, fixture.trait, call('O03.LE', fixture.rating(fixture.trait), quantity('25', 'rating_level')), fixture.source, tick=tick)
        data.update(holder=fixture.holder, holder_name='Mira', source=fixture.source, trait=fixture.trait, fact=fact,
            record_owner=record_owner, record_owner_name='Training class', peer_holder=peer_holder,
            peer_grant=str(grants[1].pk), peer_fact=str(WikiAssertion.objects.get(entry_id=peer_holder, field='actual_rating').pk), threshold='10')
    elif mode == 'followup':
        grant, base, source, replacement, assignment = fixture.ending_case()
        from cgs.worlds.test_wiki_repair_ranges import RepairRangeTests
        who = str(WikiLearnedAbility.objects.get(pk=replacement).character_id)
        capacity = fixture.entry('Available hours', 'trait')
        fixture.fact(who, 'actual_rating', '1', qualifier_id=capacity)
        _, data['availability'] = RepairRangeTests.constraint(fixture, who, capacity,
            call('O03.GE', RepairRangeTests.rating(fixture, capacity), quantity('1', 'rating_level')),
            source, purpose='compliance', tick=4)
        event = fixture.apply({'op': 'record_event', 'name': 'Earlier witnessed Ward Step', 'tick': 2,
            'ability_use': {'ability_id': str(grant.ability_id), 'actor_id': str(grant.character_id)}})
        data.update(holder=str(grant.character_id), holder_name='Tarin', source=source, replacement=replacement,
            replacement_holder=who,
            assignments=[assignment], event=event, threshold='1')
    elif mode == 'source-root-preserve':
        grant, base, earlier, later = fixture.higher_passed_case()
        earlier_evaluation = grant.retention_evaluations.filter(from_tick=0).latest('source_edit')
        data.update(holder=fixture.holder, holder_name='Mira', source=fixture.source, trait=fixture.trait,
            fact=str(later.pk), earlier_fact=str(earlier.pk), earlier_evaluation=str(earlier_evaluation.pk), threshold='10')
    elif mode.startswith('source-'):
        grant, base, fact, command = fixture.source_case(finite=mode != 'source-flag', later='5' if mode in ('source-pair', 'source-root') else '10')
        data.update(holder=fixture.holder, holder_name='Mira', source=fixture.source,
            trait=fixture.trait, fact=str(fact.pk), threshold='10')
    else:
        case, grant, fact, source, edit = fixture.interval_case(0, 6 if mode == 'finite' else None,
            status='unresolved' if mode == 'missing' else 'failed', rule_end=6 if mode == 'finite' else None)
        data.update(holder=str(grant.character_id), holder_name='Tarin', source=source,
            trait=edit['qualifier']['id'], fact=str(fact.pk) if fact else None, threshold='1')
    base = (grant.retention_evaluations.filter(from_tick=4 if mode in ('source-pair', 'source-root-preserve') else 0).latest('source_edit')
        if mode.startswith(('source-', 'inherited-')) else grant.retention_evaluations.filter(status__in=('failed', 'unresolved')).latest('source_edit'))
    data.update(grant=str(grant.pk), ability=str(grant.ability_id), base=str(base.pk), from_tick=base.from_tick,
        until_tick=base.until_tick, status=base.status)
    data['before'] = audit(data)
    print('CGS_RETENTION_REPAIR=' + json.dumps(data, default=str), flush=True)
