"""Locate reviewable order claims using explicit unresolved relationship questions."""
from collections import defaultdict, deque

ORDER_RELATIONS = {"before", "after"}
QUESTION_RELATIONS = ORDER_RELATIONS | {"related_to", "alternative_to", "part_of", "includes"}


def ordering_questions(drafts, questions):
    """Return exact link positions, without editing drafts or resolving questions.

    Evidence identifiers must refer to the same verified source ranges. Require
    distinct support for both endpoints; one broad citation alone is insufficient.
    """
    by_owner = defaultdict(list)
    for question in questions:
        if question["relation"] in QUESTION_RELATIONS:
            for endpoint in question["endpoints"]:
                by_owner[endpoint].append(question)
    findings = []
    for owner, draft in drafts.items():
        for index, link in enumerate(draft["links"]):
            target = link["target"]
            if link["relation"] not in ORDER_RELATIONS or target not in drafts:
                continue
            seen = set()
            for question in [*by_owner[owner], *by_owner[target]]:
                if question["id"] in seen:
                    continue
                seen.add(question["id"])
                left = question["evidence"] & draft["evidence"]
                right = question["evidence"] & drafts[target]["evidence"]
                if left and right and len(left | right) > 1:
                    findings.append({"owner": owner, "link_index": index, "target": target,
                                     "question": question["id"]})
    return findings


def proposal_order_questions(proposals, sources):
    """Adapt durable pending/reviewed proposal records to the same evidence route."""
    active = {str(proposal.record_id): proposal for proposal in proposals
              if proposal.decision not in ("saved", "reject")}
    open_questions = {identity: proposal for identity, proposal in active.items()
                      if proposal.kind == "question" and proposal.payload.get("commitment") == "open"
                      and any(link["relation"] in QUESTION_RELATIONS for link in proposal.payload.get("links", []))}
    if not open_questions:
        return []

    def anchors(proposal):
        return {(item["source_id"], item["start"], item["end"], item["quote"])
                for item in proposal.evidence
                if isinstance(item, dict) and item.get("source_id") in sources
                and type(item.get("start")) is int and type(item.get("end")) is int
                and 0 <= item["start"] < item["end"] and isinstance(item.get("quote"), str)
                and len(item["quote"]) == item["end"] - item["start"]}

    drafts = {identity: {"links": proposal.payload.get("links", []), "evidence": anchors(proposal)}
              for identity, proposal in active.items()}
    questions = [{"id": identity, "endpoints": [link["target"]], "relation": link["relation"],
                  "evidence": drafts[identity]["evidence"]}
                 for identity in open_questions
                 for link in drafts[identity]["links"]]
    return ordering_questions(drafts, questions)


def affected_proposals(proposals, targets, groups):
    """Walk reverse prerequisites and joint groups once, including through pending rows."""
    references, members = defaultdict(list), defaultdict(list)
    for proposal in proposals:
        for target in set(proposal.dependencies) | {link["target"] for link in proposal.payload["links"]}:
            references[target].append(proposal)
        if proposal.group:
            members[proposal.group].append(proposal)
    remaining = deque([("record", target) for target in sorted(targets)] +
                      [("group", group) for group in sorted(groups)])
    visited, expanded = set(), set()
    while remaining:
        category, identity = remaining.popleft()
        if (category, identity) in expanded:
            continue
        expanded.add((category, identity))
        for proposal in (references if category == "record" else members)[identity]:
            if proposal.pk in visited:
                continue
            visited.add(proposal.pk)
            yield proposal
            remaining.append(("record", str(proposal.record_id)))
            if proposal.group:
                remaining.append(("group", proposal.group))
