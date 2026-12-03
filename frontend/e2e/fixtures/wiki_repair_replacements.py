"""Dedicated disposable active-access repair fixtures and storage readback."""
import json, os
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from cgs.worlds.models import (MutationReceipt, WikiAbilityAssignment, WikiGrantEvaluation, WikiLearnedAbility,
    WikiRepairApplication, WikiRuleWork, WikiWorld, World)
from cgs.worlds.services import create_world
from cgs.worlds.test_wiki_repair_replacements import RepairReplacementTests
from cgs.worlds.wiki_authority_knowledge import require_authority_knowledge
from cgs.worlds.wiki_preview_profiles import PREVIEW_RUNTIME_EPOCH

assert os.environ.get('CGS_E2E_ALLOW_FIXTURES') == '1'
assert PREVIEW_RUNTIME_EPOCH == 'author-knowledge-v13'
require_authority_knowledge()
username, password = os.environ['CGS_E2E_USERNAME'], os.environ['CGS_E2E_PASSWORD']
assert username.startswith('e2e-authority-')
owner = get_user_model().objects.get(username=username)
assert owner.check_password(password)
with connection.cursor() as cursor:
    cursor.execute('SELECT current_user,rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user')
    identity = cursor.fetchone()
    assert identity[0].endswith('_runtime_knowledge_v13') and not any(identity[1:])

def audit(data):
    world = World.objects.get(pk=data['world'], owner=owner)
    assert world.title.startswith('Replacement repairs ')
    candidate = WikiLearnedAbility.objects.get(pk=data['candidate'], character__wiki_id=world.pk)
    return {'head': WikiWorld.objects.get(pk=world.pk).edit_counter,
        'receipts': MutationReceipt.objects.filter(world=world).count(),
        'original_grant': WikiLearnedAbility.objects.filter(pk=data['grant']).values().get(),
        'original_evaluation': WikiGrantEvaluation.objects.filter(pk=data['original']).values().get(),
        'assignment': WikiAbilityAssignment.objects.filter(pk=data['assignment']).values().get(),
        'candidate_acquisition': list(candidate.evaluations.order_by('pk').values()),
        'candidate_retention': list(candidate.retention_evaluations.order_by('pk').values()),
        'applications': list(WikiRepairApplication.objects.filter(base_evaluation_id=data['original']).order_by('pk').values()),
        'previews': [{'id': row.pk, 'source_edit': row.source_edit, 'state': row.state,
            'original_receipt_id': row.original_receipt_id, 'payload': row.payload,
            'output': row.chunks.get(position=0).outputs,
            'attempts': list(row.process_attempts.values('pid', 'return_code', 'receipt_id'))}
            for row in WikiRuleWork.objects.filter(wiki_id=world.pk, principal=owner,
                kind='preview_repair_ranges', chunks__position=0).order_by('created_at')]}

mode = os.environ['CGS_E2E_REPLACEMENT_MODE']
if mode == 'audit':
    data = json.loads(os.environ['CGS_E2E_REPLACEMENT_DATA'])
    print('CGS_REPAIR_REPLACEMENT=' + json.dumps(audit(data), default=str), flush=True)
else:
    assert mode in ('direct', 'followup')
    title = 'Replacement repairs ' + mode + ' ' + uuid4().hex[:8]
    unused, created = create_world(owner.pk, uuid4(), title)
    fixture = RepairReplacementTests()
    fixture.owner, fixture.world, fixture.edit = owner, created['world']['id'], 0
    fixture.path = f'/api/v1/worlds/{fixture.world}/wiki'
    fixture.browser = Client(enforce_csrf_checks=True, HTTP_HOST='localhost', headers={'X-CGS-Wiki-Read-Version': '10'})
    fixture.browser.force_login(owner)
    fixture.token = fixture.browser.get('/api/v1/session').json()['csrf_token']
    status = 'failed' if mode == 'direct' else 'unresolved'
    case = fixture.replacement_case(status)
    if mode == 'followup':
        fixture.apply({**case['command'], 'policy': 'flag', 'edits': [
            {'subject': {'kind': 'grant', 'id': case['grant']}, 'field': 'ability_access', 'qualifier': None,
                'action': 'end', 'value': None, 'effective': {'kind': 'constraints', 'terms': [{'kind': 'lower', 'tick': 3, 'inclusive': True}]}},
            {'subject': {'kind': 'ability_assignment', 'id': case['assignments'][0]}, 'field': 'assignment', 'qualifier': None,
                'action': 'remove', 'value': None, 'effective': {'kind': 'constraints', 'terms': [{'kind': 'exact', 'tick': 4}]}},
        ]})
    data = {'title': title, 'world': fixture.world, 'mode': mode, 'status': status,
        'holder': case['holder'], 'grant': case['grant'], 'original': case['original']['id'],
        'source': case['source'], 'assignment': case['assignments'][0], 'candidate': str(case['candidate'].pk),
        'candidate_holder': str(case['candidate'].character_id),
        'retention': str(case['candidate'].retention_evaluations.latest('source_edit').pk)}
    data['before'] = audit(data)
    print('CGS_REPAIR_REPLACEMENT=' + json.dumps(data, default=str), flush=True)
