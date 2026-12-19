"""Read-only evidence for the disposable saved response's checking-index journey."""
import hashlib
import json
import os
from cgs.worlds.models import (WikiWorld, WikiEntry, WikiEvent, WikiResponseEvaluation, WikiResponseTemporalProof,
    WikiAnalysisContext, WikiPropertyValue, MutationReceipt)
if os.environ.get('CGS_E2E_ALLOW_FIXTURES') != '1':
    raise RuntimeError('Use the explicitly enabled disposable fixture.')
world='daf3448b-1df1-4235-896b-99f521d62922'
wiki=WikiWorld.objects.select_related('world').get(pk=world)
proof=WikiResponseTemporalProof.objects.select_related('evaluation__emission__family').get(pk='610a1cb5-4d9c-5f08-be61-50e2a9130a5e')
original=proof.evaluation
current=WikiResponseEvaluation.objects.filter(check_id=original.check_id).latest('source_edit')
context=WikiAnalysisContext.objects.filter(wiki=wiki,consumer='response',identity=original.check_id).order_by('-source_edit').first()
screen=WikiEntry.objects.get(pk='2169d79a-624c-5074-992f-baa269d5c589',wiki=wiki)
event=WikiEvent.objects.get(wiki=wiki,name='Tile departure')
values=list(WikiPropertyValue.objects.filter(subject__wiki=wiki).order_by('pk').values())
result={'world':world,'title':wiki.world.title,'head':wiki.edit_counter,'receipts':MutationReceipt.objects.filter(world_id=world).count(),
    'tile':str(WikiEntry.objects.get(wiki=wiki,name='Ceramic tile').pk),'ability':str(original.emission.family.entry_id),'response':original.result['receivers'][0]['response_id'],
    'screen':{'id':str(screen.pk),'name':screen.name},'event':{'id':str(event.pk),'precision':event.date_precision,'tick':event.tick},
    'original_evaluation':str(original.pk),'original_proof':str(proof.pk),
    'proof_digest':hashlib.sha256(json.dumps(proof.snapshot,sort_keys=True,default=str).encode()).hexdigest(),
    'property_digest':hashlib.sha256(json.dumps(values,sort_keys=True,default=str).encode()).hexdigest(),
    'evaluations':WikiResponseEvaluation.objects.filter(check_id=original.check_id).count(),
    'current':{'id':str(current.pk),'source':current.source_edit,'resource':current.result},
    'context':{'id':str(context.pk),'source':context.source_edit,'keys':list(context.dependencies.order_by('key').values_list('key',flat=True))} if context else None}
print('CGS_TEMPORAL_INDEX='+json.dumps(result,default=str))
