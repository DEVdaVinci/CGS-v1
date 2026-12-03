"""Guarded disposable native retention cases; preserve the existing owner login."""
import json, os
from copy import deepcopy
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from cgs.worlds.models import (MutationReceipt, WikiAbilityAssignment, WikiAssertion, WikiEvent, WikiLearnedAbility,
    WikiRetentionRepairApplication, WikiRuleWork, WikiWorld, World)
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_retention_repairs import RetentionRepairTests
from cgs.worlds.test_wiki_actor_activation import ActorActivationTests
from cgs.worlds.test_wiki_action_composition import role, ref
from cgs.worlds.test_wiki_expressions import call, literal, quantity
from cgs.worlds.wiki_authority_knowledge import require_authority_knowledge
from cgs.worlds.wiki_preview_profiles import PREVIEW_RUNTIME_EPOCH

assert os.environ.get('CGS_E2E_ALLOW_FIXTURES') == '1'
assert PREVIEW_RUNTIME_EPOCH == 'author-knowledge-v14'
assert ('worlds', '0068_retention_repair_applications') in MigrationExecutor(connection).loader.applied_migrations
require_authority_knowledge()
username, password = os.environ['CGS_E2E_USERNAME'], os.environ['CGS_E2E_PASSWORD']
assert username.startswith('e2e-authority-')
owner = get_user_model().objects.get(username=username)
assert owner.check_password(password)
with connection.cursor() as cursor:
    cursor.execute('SELECT current_user,rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user')
    identity = cursor.fetchone()
    assert identity[0].endswith('_runtime_knowledge_v14') and not any(identity[1:])

def audit(data):
    world = World.objects.get(pk=data['world'], owner=owner)
    assert world.title.startswith('Continuing repairs ')
    grant = WikiLearnedAbility.objects.get(pk=data['grant'], character__wiki_id=world.pk)
    return {'head': WikiWorld.objects.get(pk=world.pk).edit_counter,
        'receipts': MutationReceipt.objects.filter(world=world).count(),
        'grant': WikiLearnedAbility.objects.filter(pk=grant.pk).values().get(),
        'acquisition': list(grant.evaluations.order_by('pk').values()),
        'retention': list(grant.retention_evaluations.order_by('pk').values()),
        'facts': list(WikiAssertion.objects.filter(entry__wiki_id=world.pk).order_by('pk').values()),
        'assignments': list(WikiAbilityAssignment.objects.filter(pk__in=data.get('assignments', [])).order_by('pk').values()),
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
    assert mode in ('finite', 'missing', 'followup', 'actor')
    title = 'Continuing repairs ' + mode + ' ' + uuid4().hex[:8]
    unused, created = create_world(owner.pk, uuid4(), title)
    fixture = ActorActivationTests() if mode == 'actor' else RetentionRepairTests()
    fixture.owner, fixture.world, fixture.edit = owner, created['world']['id'], 0
    fixture.path = f'/api/v1/worlds/{fixture.world}/wiki'
    fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST='localhost', headers={'X-CGS-Wiki-Read-Version': '10'})
    fixture.browser.force_login(owner)
    fixture.token = fixture.browser.get('/api/v1/session').json()['csrf_token']
    data = {'mode': mode, 'title': title, 'world': fixture.world, 'assignments': []}
    if mode == 'actor':
        fixture.setup_activation()
        fixture.award()
        trait = fixture.entry('Private continuing credential', 'trait', author_only=True)
        fact = fixture.fact(fixture.holder, 'actual_rating', '5', qualifier_id=trait, author_only=True)
        definition = deepcopy(fixture.definition)
        definition.update(family=str(uuid4()), purpose='retention', expression=call('O03.GE', call('O02',
            subject=role(), field=literal('text', value='actual_rating'), qualifier=ref('trait', trait)), quantity('10', 'rating_level')))
        fixture.apply({'op': 'save_definition_revision', 'version': 1, 'definition': definition, 'supersedes': None, 'policy': 'flag'})
        assessment = fixture.teach_assessment(6)
        grant = fixture.grant
        data.update(holder=fixture.holder, holder_name='Mira', source=fixture.private, trait=trait, fact=fact,
            assessment=assessment, use_lesson=fixture.lesson, private=fixture.private, resource=fixture.resource, threshold='10')
    elif mode == 'followup':
        grant, base, source, replacement, assignment = fixture.ending_case()
        event = fixture.apply({'op': 'record_event', 'name': 'Earlier witnessed Ward Step', 'tick': 2,
            'ability_use': {'ability_id': str(grant.ability_id), 'actor_id': str(grant.character_id)}})
        data.update(holder=str(grant.character_id), holder_name='Tarin', source=source, replacement=replacement,
            replacement_holder=str(WikiLearnedAbility.objects.get(pk=replacement).character_id),
            assignments=[assignment], event=event, threshold='1')
    else:
        case, grant, fact, source, edit = fixture.interval_case(0, 6 if mode == 'finite' else None,
            status='unresolved' if mode == 'missing' else 'failed', rule_end=6 if mode == 'finite' else None)
        data.update(holder=str(grant.character_id), holder_name='Tarin', source=source,
            trait=edit['qualifier']['id'], fact=str(fact.pk) if fact else None, threshold='1')
    base = grant.retention_evaluations.filter(status__in=('failed', 'unresolved')).latest('source_edit')
    data.update(grant=str(grant.pk), ability=str(grant.ability_id), base=str(base.pk), from_tick=base.from_tick,
        until_tick=base.until_tick, status=base.status)
    data['before'] = audit(data)
    print('CGS_RETENTION_REPAIR=' + json.dumps(data, default=str), flush=True)
