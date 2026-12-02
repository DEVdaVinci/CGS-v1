"""Read the immutable native zone reproducer and its reusable declaration seed."""
import hashlib
import json
import os
from cgs.worlds.models import (WikiAssertion, WikiEntry, WikiPropertyValue, WikiResponseEvaluation,
    WikiRuleRevision, WikiRuleWork, WikiRuleWorkChunk, MutationReceipt)
if os.environ.get('CGS_E2E_ALLOW_FIXTURES') != '1':
    raise RuntimeError('Use the explicitly enabled disposable fixture.')
world='c3b8bf4e-c1bf-4b87-80b8-d8a056d064b1'
old=WikiRuleWork.objects.get(pk='aa136c72-1bb0-44f1-aaac-f5bf3bce635a',wiki_id=world)
digest=hashlib.sha256()
for query in (WikiAssertion.objects.filter(entry__wiki_id=world), WikiPropertyValue.objects.filter(subject__wiki_id=world),
        WikiResponseEvaluation.objects.filter(emission__family__entry__wiki_id=world)):
    for row in query.order_by('pk').values():
        digest.update(json.dumps(row,sort_keys=True,default=str).encode())
result={'world':world,'title':old.wiki.world.title,'account':str(old.principal_id),'request':old.payload['request'],
    'old_key':old.payload['preview_key'],'original':WikiRuleWorkChunk.objects.get(work=old,position=0).outputs,
    'canonical':{'head':old.wiki.edit_counter,'receipts':MutationReceipt.objects.filter(world_id=world).count(),'digest':digest.hexdigest()},
    'entries':list(WikiEntry.objects.filter(wiki_id=world).order_by('pk').values('id','name','kind')),
    'definitions':list(WikiRuleRevision.objects.filter(family__entry__wiki_id=world).order_by('source_edit').values('id','definition')),
    'facts':list(WikiAssertion.objects.filter(entry__wiki_id=world,from_tick__isnull=False).values('id','entry_id','field','value','from_tick','until_tick')),
    'values':list(WikiPropertyValue.objects.filter(subject__wiki_id=world).order_by('source_edit').values('subject_id','property_id','value','from_tick','until_tick','source_id','author_only'))}
print('CGS_ZONE_HISTORY='+json.dumps(result,default=str))
