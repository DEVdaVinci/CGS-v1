"""Optional lossless input transport for independent direct-window audit alignment."""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256

from .contracts import canonical, ContractError
from . import direct_audit as comparison

VERSION = "cgs.direct-alignment-input.v1"
CONTENT = ("k", "title", "desc", "commit", "holder", "basis", "conf", "qual", "classes",
           "attrs", "time", "links", "alts", "why")
BODY = {"key", "excerpt", "citations", "drafts", "audits", "rank", "open", "residual", "holds",
        "uncovered", "audit_notices", "audit_graph_issue", "order_questions", "order_domains"}
OBS = ("open", "residual", "holds")
FACETS = {"k", "commit", "holder", "basis", "conf"}
HEADER = """Input is indexed, lossless JSON. Echo the supplied key. Decode as follows.
content=[k,title,desc,commit,holder,basis,conf,qual,classes,attrs,time,links,alts,why].
Null or trailing omission means absent; k,commit,holder,basis,conf are indices in the same-named table in facets.
Draft row=[kind facet index,content,polarity index,frame index,proof index,groups].
Each group=[proof index,field path indices] supplies the exact fields at paths; all groups together form the field-to-citation map.
Audit row=[content,proof index]. Every proof index selects an ordered citation-index list in proofs. Output citation references always index citations directly, never proofs.
Citation=[span index,relation]; spans contain [start,end] relative to excerpt. Preserve each citation index and role.
Open/residual/holds are [draft or -1,category,relation,reason index,proof index].
Order domain flags' final item is a proof index. Other order flags are unchanged.
Rank rows are prefixes; append every absent draft index in increasing order. Rank is never a filter.
All directories, qualifiers, fields, notices, unresolved and evidence roles remain in scope.
"""
_start = comparison.INSTRUCTIONS.index("The excerpt")
_end = comparison.INSTRUCTIONS.index("Return only [key")
# Keep semantic instructions describing the underlying content aliases and compact nested rows.
_existing = comparison.INSTRUCTIONS[_start:_end]
# Remove only the superseded layout lines. Preserve nested content conventions and reader semantics.
_existing = _existing.replace("The excerpt is supplied once; citations are [start,end,relation] offsets relative to it.\n", "")
_existing = _existing.replace("Each draft is [kind,compact content,polarity,frame,citation indices,field-to-citation indices].\nEach audit entry is [compact content,citation indices]. ", "")
INSTRUCTIONS = comparison.INSTRUCTIONS[:_start] + HEADER + _existing + comparison.INSTRUCTIONS[_end:]
INSTRUCTIONS = INSTRUCTIONS.replace("Order domain flags\nare [draft,link index,target,citation indices]", "Order domain flags\nare [draft,link index,target,proof index]")


def _digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def _require(ok, reason):
    if not ok:
        raise ContractError("alignment_input_" + reason)


def _encode(body):
    _require(isinstance(body, dict) and set(body) == BODY, "body_shape")
    facets = {key: [] for key in sorted(FACETS | {"polarity", "frame"})}
    spans, proofs, paths, reasons = [], [], [], []

    def index(table, value):
        if value not in table:
            table.append(deepcopy(value))
        return table.index(value)

    def pack(content_row):
        _require(isinstance(content_row, dict) and set(content_row) <= set(CONTENT)
                and all(value is not None for value in content_row.values()), "content_shape")
        last = max((CONTENT.index(key) + 1 for key in content_row), default=0)
        return [None if key not in content_row else index(facets[key], content_row[key])
                if key in FACETS else deepcopy(content_row[key]) for key in CONTENT[:last]]

    citations = [[index(spans, row[:2]), row[2]] for row in body["citations"]]
    drafts = []
    for kind, payload, polarity, frame, evidence, fields in body["drafts"]:
        groups = defaultdict(list)
        for path, refs in sorted(fields.items()):
            groups[index(proofs, refs)].append(index(paths, path))
        drafts.append([index(facets["k"], kind), pack(payload), index(facets["polarity"], polarity),
                       index(facets["frame"], frame), index(proofs, evidence), list(map(list, groups.items()))])
    audits = [[pack(row), index(proofs, evidence)] for row, evidence in body["audits"]]

    rank = []
    for row in body["rank"]:
        end = len(row)
        while end > 0 and (end == len(row) or row[end-1] < row[end]):
            end -= 1
        rank.append(row[:end])

    observations = {field: [[owner, category, relation, index(reasons, reason), index(proofs, refs)]
                            for owner, category, relation, reason, refs in body[field]] for field in OBS}
    domains = [[owner, link, target, index(proofs, refs)]
               for owner, link, target, refs in body["order_domains"]]
    out = {**deepcopy({k: body[k] for k in BODY - {"citations", "drafts", "audits", "rank", "order_domains", *OBS}}),
           "spans": spans, "citations": citations, "drafts": drafts, "audits": audits, "facets": facets,
           "proofs": proofs, "paths": paths, "reasons": reasons, "rank": rank, **observations, "order_domains": domains}
    return out


def _expand(packed, *, expected_body_digest):
    """Check exact canonical roundtrip against the independently prepared body digest."""
    try:
        def lookup(table, i):
            _require(type(i) is int and 0 <= i < len(table), "invalid_handle")
            return deepcopy(table[i])

        facets, proofs, paths, reasons = (packed[k] for k in ("facets", "proofs", "paths", "reasons"))

        def content(row):
            _require(isinstance(row, list) and len(row) <= len(CONTENT), "content_shape")
            return {key: lookup(facets[key], value) if key in FACETS else deepcopy(value)
                    for key, value in zip(CONTENT, row) if value is not None}

        result = {key: deepcopy(packed[key]) for key in BODY - {"citations", "drafts", "audits", "rank", "order_domains", *OBS}}
        result["citations"] = [lookup(packed["spans"], span) + [relation] for span, relation in packed["citations"]]
        result["drafts"] = []
        for kind, payload, polarity, frame, evidence, groups in packed["drafts"]:
            fields = {}
            for proof, indices in groups:
                for i in indices:
                    path = lookup(paths, i)
                    _require(path not in fields, "duplicate_field")
                    fields[path] = lookup(proofs, proof)
            result["drafts"].append([lookup(facets["k"], kind), content(payload), lookup(facets["polarity"], polarity),
                                     lookup(facets["frame"], frame), lookup(proofs, evidence), fields])
        result["audits"] = [[content(row), lookup(proofs, proof)] for row, proof in packed["audits"]]
        for field in OBS:
            result[field] = [[owner, category, relation, lookup(reasons, reason), lookup(proofs, proof)]
                             for owner, category, relation, reason, proof in packed[field]]
        result["order_domains"] = [[owner, link, target, lookup(proofs, proof)]
                                   for owner, link, target, proof in packed["order_domains"]]
        count = len(result["drafts"])
        result["rank"] = []
        for prefix in packed["rank"]:
            _require(isinstance(prefix, list) and all(type(i) is int and 0 <= i < count for i in prefix)
                    and len(prefix) == len(set(prefix)), "invalid_rank")
            result["rank"].append(prefix + [i for i in range(count) if i not in prefix])
        _require(_digest(result) == expected_body_digest, "stale_body")
        _require(canonical(_encode(result)) == canonical(packed), "noncanonical")
        return result
    except (TypeError, KeyError, ValueError, IndexError) as error:
        if isinstance(error, ContractError):
            raise
        raise ContractError("alignment_input_invalid_wire") from None


def _reservation(wire, basis):
    return (len(wire.encode("utf-8")) + len(INSTRUCTIONS.encode("utf-8"))
            + len(basis["model"].encode("utf-8")) + 7000 + basis["output_cap"])


def prepare_alignment_transport(packet, source, region, audit_result, *, reservation_cap=40000, **kwargs):
    """Prepare an exact alternate input while retaining original output semantics.

    The existing authorized audit preparation verifies the source, receipt and
    field evidence. Its complete local request is retained for decoder validation.
    """
    _require(type(reservation_cap) is int and 0 < reservation_cap <= 40000, "reservation_cap")
    # Pack a locally bounded snapshot before applying provider admission to
    # the actual transmitted wire. The larger snapshot is never dispatched.
    legacy = comparison._prepare_audit_snapshot(packet, source, region, audit_result, **kwargs)
    body = comparison._json(legacy["input"])
    packed = _encode(body)
    body_digest = _digest(body)
    _require(_expand(packed, expected_body_digest=body_digest) == body, "roundtrip")
    transport_basis = {"legacy_key": legacy["key"], "legacy_body_digest": body_digest,
                       "packed_body_digest": _digest(packed), "instructions_digest": _digest(INSTRUCTIONS),
                       "legacy_basis_digest": _digest(legacy["basis"]), "reservation_cap": reservation_cap}
    key = _digest([VERSION, transport_basis])
    packed["key"] = key
    wire = canonical(packed)
    reservation = _reservation(wire, legacy["basis"])
    _require(reservation <= reservation_cap, "reservation_exceeded")
    return {"key": key, "basis": deepcopy(legacy["basis"]), "transport_basis": transport_basis,
            "instructions": INSTRUCTIONS, "input": wire, "reservation": reservation, "legacy": legacy}


def decode_alignment_transport(request, raw, *, status, output_tokens, expected_packet_digest,
                               expected_audit_digest, expected_request_key):
    """Validate the actual receipt, rebind its key, and apply the legacy decoder.

    Only the response key changes in the deterministic validation copy. The
    model must provide both original disposition directories, their distinct
    reasons and citations, and all required risks. The actual response hash is
    retained separately from the validation copy's hash.
    """
    legacy = request["legacy"]
    basis = request["basis"]
    transport = request["transport_basis"]
    key = request["key"]
    _require(request["instructions"] == INSTRUCTIONS and key == expected_request_key == _digest([VERSION, transport])
             and basis == legacy["basis"] and _digest(basis) == transport["legacy_basis_digest"]
             and legacy["key"] == transport["legacy_key"] and _digest(INSTRUCTIONS) == transport["instructions_digest"],
             "stale_basis")
    _require(type(transport["reservation_cap"]) is int and 0 < transport["reservation_cap"] <= 40000
             and request["reservation"] == _reservation(request["input"], basis) <= transport["reservation_cap"],
             "reservation_exceeded")
    packed = comparison._json(request["input"])
    _require(isinstance(packed, dict) and packed.get("key") == key
             and canonical(packed) == request["input"], "invalid_wire")
    packed["key"] = legacy["key"]
    _require(_digest(packed) == transport["packed_body_digest"], "stale_wire")
    restored = _expand(packed, expected_body_digest=transport["legacy_body_digest"])
    _require(canonical(restored) == legacy["input"], "stale_legacy_wire")
    comparison._receipt({"status": status, "output_tokens": output_tokens, "output_cap": basis["output_cap"]})
    _require(isinstance(raw, str) and 0 < len(raw.encode("utf-8")) <= 2 * 1024 * 1024, "invalid_response")
    response = comparison._json(raw)
    _require(isinstance(response, list) and len(response) == 4 and response[0] == key, "wrong_response_key")
    rebound = canonical([legacy["key"], *response[1:]])
    result = comparison.decode_audit_comparison(
        legacy, rebound, status=status, output_tokens=output_tokens,
        expected_packet_digest=expected_packet_digest, expected_audit_digest=expected_audit_digest,
        expected_request_key=legacy["key"],
    )
    result["transport"] = {"schema": VERSION, "legacy_request_key": result["request_key"],
                           "legacy_response_digest": result["response_digest"]}
    result["request_key"] = key
    result["response_digest"] = sha256(raw.encode("utf-8")).hexdigest()
    return result
