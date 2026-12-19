"""Read the preserved native resource failures; never alter their canon."""
import hashlib
import json
import os
from cgs.worlds.models import (WikiAssertion, WikiEntry, WikiGrantEvaluation, WikiRetentionEvaluation,
    WikiGrantTemporalProof, WikiRuleWork, WikiRuleWorkChunk, MutationReceipt)
from cgs.worlds.services import digest_json
from cgs.worlds.wiki_preview_profiles import AUTHOR_FRAME_PROFILE

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Use the explicitly enabled disposable fixture.")
cases = []
for world in ("05d013bd-77f6-4fc9-a41a-e9c3f96269d2", "1fa78402-af6a-41f1-bc02-de676464e4fb"):
    old = WikiRuleWork.objects.filter(wiki_id=world, kind="preview_rule", state="complete").exclude(
        payload__has_key="provider_profile").order_by("created_at").first()
    request = old.payload["request"]
    digest = hashlib.sha256()
    for query in (WikiAssertion.objects.filter(entry__wiki_id=world),
            WikiGrantEvaluation.objects.filter(grant__character__wiki_id=world),
            WikiRetentionEvaluation.objects.filter(grant__character__wiki_id=world),
            WikiGrantTemporalProof.objects.filter(grant__character__wiki_id=world)):
        for row in query.order_by("pk").values():
            digest.update(json.dumps(row, sort_keys=True, default=str).encode())
    current = WikiRuleWork.objects.filter(wiki_id=world, principal_id=old.principal_id,
        payload__provider_profile=AUTHOR_FRAME_PROFILE, payload__preview_digest=digest_json(request))
    cases.append({"world": world, "title": old.wiki.world.title, "holder": request["subject"]["id"],
        "holder_name": WikiEntry.objects.get(pk=request["subject"]["id"]).name, "request": request,
        "old": str(old.pk), "old_key": old.payload["preview_key"], "original": WikiRuleWorkChunk.objects.get(work=old, position=0).outputs,
        "canonical": {"head": old.wiki.edit_counter, "receipts": MutationReceipt.objects.filter(world_id=world).count(), "digest": digest.hexdigest()},
        "current": [{"id": str(work.pk), "capture": work.cursor.get("temporal", {}).get("capture"),
            "result": WikiRuleWorkChunk.objects.get(work=work, position=0).outputs,
            "attempts": list(work.process_attempts.order_by("generation").values("pid", "return_code", "elapsed_seconds", "peak_memory_bytes", "receipt_id"))}
            for work in current.order_by("pk")]})
print("CGS_WORKING_HISTORY=" + json.dumps(cases, default=str))
