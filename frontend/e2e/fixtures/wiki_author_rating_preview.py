"""Read-only acceptance of the populated legacy author-preview reproducer."""
import hashlib
import json
import os

from cgs.worlds.models import (MutationReceipt, WikiAssertion, WikiGrantEvaluation, WikiGrantTemporalProof,
    WikiLearnedAbility, WikiRetentionEvaluation, WikiRuleRevision, WikiRuleWork, WikiRuleWorkChunk, WikiWorld)
from cgs.worlds.services import digest_json
from cgs.worlds.wiki_preview_profiles import AUTHOR_RATING_PROFILE

if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1":
    raise RuntimeError("Use the explicitly enabled disposable acceptance fixture.")

world = "3b304cf6-136c-4f2c-a516-6eedea59a970"
old = WikiRuleWork.objects.get(pk="e945a746-b6e9-4802-bf08-883f7dfd8f74", wiki_id=world, state="complete")
assert old.source_edit == WikiWorld.objects.get(pk=world).edit_counter == 12
assert "provider_profile" not in old.payload
request = old.payload["request"]
ability = WikiRuleRevision.objects.get(pk=request["definition"]["revision"]).family.entry_id
grant = WikiLearnedAbility.objects.get(character_id=request["subject"]["id"], ability_id=ability)
query = WikiRuleWork.objects.filter(wiki_id=world, principal_id=old.principal_id, kind="preview_rule",
    payload__provider_profile=AUTHOR_RATING_PROFILE, payload__preview_digest=digest_json(request))
digest = hashlib.sha256()
for rows in (WikiAssertion.objects.filter(entry__wiki_id=world),
        WikiGrantEvaluation.objects.filter(grant__character__wiki_id=world),
        WikiRetentionEvaluation.objects.filter(grant__character__wiki_id=world),
        WikiGrantTemporalProof.objects.filter(grant__character__wiki_id=world)):
    for row in rows.order_by("pk").values():
        digest.update(json.dumps(row, sort_keys=True, default=str, separators=(",", ":")).encode())
current = [{"id": str(work.pk), "provider": work.payload["provider_profile"], "source": work.source_edit,
    "capture": work.cursor["temporal"]["capture"], "result": WikiRuleWorkChunk.objects.get(work=work, position=0).outputs,
    "attempts": list(work.process_attempts.order_by("generation").values("pid", "receipt_id", "source_edit", "return_code",
        "peak_memory_bytes", "elapsed_seconds", "profile"))} for work in query.order_by("pk")]
result = {"world": world, "title": old.wiki.world.title, "holder": request["subject"]["id"], "request": request,
    "grant": str(grant.pk),
    "legacy_work": str(old.pk), "legacy_key": old.payload["preview_key"],
    "original": WikiRuleWorkChunk.objects.get(work=old, position=0).outputs,
    "canonical": {"head": 12, "receipts": MutationReceipt.objects.filter(world_id=world).count(), "digest": digest.hexdigest()},
    "current": current}
print("CGS_AUTHOR_RATING=" + json.dumps(result, default=str))
