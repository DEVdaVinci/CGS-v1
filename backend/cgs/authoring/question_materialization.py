"""Construct a pending, source-grounded author question from exact feedback."""
from hashlib import sha256

from .contracts import FEEDBACK_V4, SYNTH_RECORD, canonical, validate, validate_content


def feedback_question_payload(item, *, title="Unresolved interpretation question"):
    payload = {
        "title": title,
        "description": ("The analysis recorded an unresolved interpretation. Its reported trigger was\n"
                        f"{item['trigger']}\n\nIts reported resolution or remaining question was\n"
                        f"{item['resolution']}\n\nThe author may review the source evidence and clarify this question."),
        "commitment": "open", "holder": "", "basis": "unknown", "confidence": "unknown",
        "qualifiers": [], "classifications": [], "attributes": [], "links": [], "alternatives": [],
        "time": {"domain": "unknown", "description": "", "lower": None, "upper": None, "exact": None},
        "reason": "The original feedback remains open for author review.",
    }
    validate_content(payload)
    return payload


def materialize_author_questions(records, feedback, reading_map, *, existing=(), confirmations=()):
    """Expand current unresolved author decisions without inventing a world fact.

    Only use readings already mapped to substantive candidates or confirmations.
    Existing possible question duplicates remain reviewable as feedback, rather
    than guessing that differently worded questions are identical.
    """
    by_key = {row["key"]: row for row in records}
    existing_questions = [row for row in records if row["kind"] == "question"]
    covered = {key for row in records if row["kind"] != "question" for key in row["reading_ids"]}
    covered.update(key for row in confirmations for key in row["reading_ids"])
    additions, outcomes, seen = [], [], set()
    for item in feedback:
        if item.get("action") != "author_clarification":
            continue
        validate(FEEDBACK_V4, item)
        digest = sha256(canonical(item).encode()).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        key = "question:" + digest
        ids = list(dict.fromkeys(item["reading_ids"]))
        outcome = {"digest": digest, "reading_ids": ids}
        if (item["requires_recheck"] or item["reread_reading_ids"] or item["reread_question"] or
                item["reread_reason"] != "none" or not ids or not set(ids) <= covered or
                any(not reading_map.get(identifier) for identifier in ids)):
            outcomes.append({**outcome, "status": "held_unmapped_or_unresolved_source"})
            continue
        anchors = sorted({anchor for identifier in ids for anchor in reading_map[identifier]})
        if len(anchors) > 5000:
            outcomes.append({**outcome, "status": "held_evidence_limit"})
            continue
        title = item["trigger"][:149] + "…" if len(item["trigger"]) > 150 else item["trigger"]
        payload = feedback_question_payload(item, title=title)
        record = {"key": key, "kind": "question", **payload, "operation": "create", "target": "",
                  "group": "", "requires": [], "canonical_ref": "", "reading_ids": ids, "evidence_ids": anchors}
        validate(SYNTH_RECORD, record)
        saved = next((row for row in existing if row.get("kind") == "question" and
                      row.get("payload", {}).get("description") == payload["description"] and
                      row["payload"].get("commitment") == "open"), None)
        if key in by_key:
            if canonical(by_key[key]) == canonical(record):
                outcomes.append({**outcome, "status": "existing_candidate", "candidate_key": key})
            else:
                outcomes.append({**outcome, "status": "held_candidate_collision"})
        elif any(set(row["reading_ids"]) & set(ids) for row in existing_questions):
            outcomes.append({**outcome, "status": "review_possible_question_overlap"})
        elif saved:
            outcomes.append({**outcome, "status": "existing_saved_question", "saved_record_id": saved.get("id")})
        elif len(records) + len(additions) >= 1000:
            outcomes.append({**outcome, "status": "held_record_limit"})
        else:
            additions.append(record)
            outcomes.append({**outcome, "status": "created", "candidate_key": key})
    return additions, outcomes
