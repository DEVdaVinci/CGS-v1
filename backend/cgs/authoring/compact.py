"""Request-only representations of grounded authoring readings and context.

All keys and evidence handles are assigned by the caller before compaction.
Persisted readings, proposal validation and evidence inheritance are unchanged.
"""
from collections import Counter
from copy import deepcopy
import json
import re


COMPACT_INPUT_INSTRUCTIONS = """The compact reading input uses exact existing reading (R), evidence (E) and support (S) handles.
Index objects have columns and rows; each row follows the listed column order.
Each reading's evidence array lists its E handles. The evidence_table maps each E handle to
[source, start_character, end_character, relation, exact_quote, support_id]. A numeric source
is a zero-based position in source_ids (also used in a reading index's sources column); a
string source is an exact source ID. The original
quote, offsets, relation and support identity are unchanged. Shared E handles refer to one
locator; equal S handles represent one origin even across distinct locators. The source
manifest supplies source labels and lineage. The compact table supplies input references
only; return the normal output schema with exact reading and evidence handles.
"""

COMPACT_PARTITION_INSTRUCTIONS = """Every reading identity, typed link and support origin is visible in session_index.
Full descriptions are supplied in readings and related_readings.
The related_readings list provides full detail for every known directly linked reading outside
this partition, including incoming links, plus selected common support, lexical overlap and
nearby or related source regions. It can
omit context, including distant evidence. An absent detail is not evidence of absence.
Use all indexed identities and connections when evaluating whether meanings could overlap;
where omitted detail is necessary for a material decision, retain the ambiguity and identify
the involved handles in context_review feedback. Do not request a source reread solely because
context detail is omitted. Only readings (not related_readings or session_index) and their E
handles are eligible support for this partition's records or augmentations. Preserve earlier
proposal keys when they identify the same supported identity; the earlier proposal index
includes every identity, typed link target, explicit prerequisite and joint group, even when
full details are omitted. Feedback and intermediate connection
indices maintain global references; separate detail lists preserve selected full findings.
"""

COMPACT_WORKSPACE_INSTRUCTIONS = """The permitted workspace context can include complete records, Wiki catalog entries,
prior rejections and the authorized browsing context. When indexes and omitted_detail_counts
are present, the indexes list every identity in that permitted context, including their known
typed links and corrected field labels. Only the corresponding detail lists contain full
current values and the complete meaning of selected prior rejections. The indexes may abbreviate
the meaning of a prior rejection. Respect the exact rejection and context signatures and
current reviewed_changes; do not infer prior field values. A selected browsing record is
context only. Neither its presence nor a prior rejection establishes a new fictional fact.
Use exact IDs. An indexed identity is eligible for consideration under the existing
authorization, but where an update or identity decision requires omitted current details,
retain the ambiguity and request context_review with the grounded reading handles involved.
The absence of full details does not establish the absence of a saved identity, correction,
relationship or rejection. Do not request an original-source reread merely to obtain omitted
workspace detail, and do not guess missing field values, links, prior decisions or identities.
"""


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True))


def compact_reading_batch(readings, source_manifest):
    """Preserve every reading field and deduplicate its exact evidence locators."""
    source_ids = [source["id"] for source in source_manifest]
    source_indices = {source_id: index for index, source_id in enumerate(source_ids)}
    evidence_table = {}
    compact = []
    for row in readings:
        handles = []
        for anchor in row["evidence"]:
            handle = anchor["id"]
            source = source_indices.get(anchor["source_id"], anchor["source_id"])
            locator = [source, anchor["start"], anchor["end"], anchor["relation"],
                       anchor["quote"], anchor["support_id"]]
            # A handle should always identify the same immutable locator. Fail
            # explicitly if the upstream inventory violates that invariant.
            if evidence_table.setdefault(handle, locator) != locator:
                raise ValueError("inconsistent_compact_evidence_handle")
            handles.append(handle)
        compact.append({**row, "evidence": handles})
    return {"readings": compact, "evidence_table": evidence_table, "source_ids": source_ids}


def compact_readings_index(readings, *, excerpt_chars=100, source_ids=None):
    """Keep every identity, support origin and typed target in the global skeleton."""
    index = {
        "columns": ["key", "kind", "title", "commitment", "holder", "source_region", "prior_recheck",
                    "links(relation,target)", "support_ids"],
        "rows": [[row["key"], row["kind"], row["title"], row["commitment"], row["holder"],
                  row["source_region"], row.get("prior_recheck"),
                  [[link["relation"], link["target"]] for link in row["links"]],
                  list(dict.fromkeys(anchor["support_id"] for anchor in row["evidence"]))] for row in readings],
    }
    if excerpt_chars:
        index["columns"].append("description_excerpt")
        for cells, reading in zip(index["rows"], readings):
            cells.append(reading["description"][:excerpt_chars])
    if source_ids is not None:
        positions = {source_id: position for position, source_id in enumerate(source_ids)}
        index["columns"].append("sources")
        for cells, reading in zip(index["rows"], readings):
            cells.append(list(dict.fromkeys(positions.get(anchor["source_id"], anchor["source_id"])
                                           for anchor in reading["evidence"])))
    return index


def plan_compact_batches(readings, source_manifest, *, max_readings=30, max_chars=60000, tail_slack=0, packed=False,
                         support_aware=False):
    """Bound generation by actual compact detail size and a normal reading limit."""
    if max_readings < 1 or max_chars < 1 or tail_slack < 0 or tail_slack > 5:
        raise ValueError("invalid_compact_batch_limits")

    if packed:
        from .compact_transport import pack_reading

    # Precompute the exact JSON contribution once. Batch growth appends one row
    # and only the evidence locators which are new to that batch.
    empty = _size(compact_reading_batch([], source_manifest))
    row_sizes = []
    locator_sizes = {}
    locators = {}
    for reading in readings:
        single = compact_reading_batch([reading], source_manifest)
        row = single["readings"][0]
        if packed:
            row = pack_reading(row)
        row_sizes.append(_size(row))
        for handle, locator in single["evidence_table"].items():
            if locators.setdefault(handle, locator) != locator:
                raise ValueError("inconsistent_compact_evidence_handle")
            locator_sizes[handle] = _size({handle: locator}) - 2

    def sizes_from(start, limit):
        size = empty
        seen = set()
        for position in range(start, limit):
            size += row_sizes[position] + int(position != start)
            for anchor in readings[position]["evidence"]:
                handle = anchor["id"]
                if handle not in seen:
                    size += locator_sizes[handle] + int(bool(seen))
                    seen.add(handle)
            yield size

    ranges = []
    prior_support = set()
    expanded_readings = max_readings + min(10, max_readings // 3)
    expanded_chars = max_chars + max_chars * 5 // 12

    def shares_prior_support(start, end):
        # A sizing hint only: every distinct reading remains in the mapping
        # inventory, even when its exact support appeared in an earlier batch.
        return 4 * sum(any(anchor["support_id"] in prior_support for anchor in row["evidence"])
                       for row in readings[start:end]) >= 3 * (end - start)

    def bounded_end(start, limit, chars):
        end = start + 1
        for stop, size in enumerate(sizes_from(start, min(len(readings), start + limit)), start + 1):
            if size > chars:
                break
            end = stop
        return end

    start = 0
    while start < len(readings):
        end = bounded_end(start, max_readings, max_chars)
        if support_aware:
            extended_end = bounded_end(start, expanded_readings, expanded_chars)
            if extended_end > end and shares_prior_support(start, extended_end):
                end = extended_end
            prior_support.update(anchor["support_id"] for row in readings[start:end] for anchor in row["evidence"])
        ranges.append((start, end))
        start = end
    # A tiny extra partition can repeat the whole global index and candidate
    # context for only one or two readings. Keep the hard detail size bound
    # and permit a small explicit adjustment to the ordinary reading limit.
    if tail_slack and len(ranges) > 1:
        previous_start, tail_start = ranges[-2]
        _, tail_end = ranges[-1]
        if (tail_end - tail_start <= tail_slack and tail_end - previous_start <= max_readings + tail_slack and
                max(sizes_from(previous_start, tail_end)) <= max_chars):
            ranges[-2:] = [(previous_start, tail_end)]
    return ranges


_COMMON_WORDS = frozenset("the a an and or but if as of to in on at by is are was were be been for from with "
                          "not it this that these those they their his her its he she will would should can could "
                          "may might must have had has does did do about into also only some same more than one "
                          "other which who what when where how an author reading source context character".split())


def _terms(text):
    return {word for word in re.findall(r"[^\W_]+", text.casefold()) if len(word) >= 3 and word not in _COMMON_WORDS}


def _reading_terms(row):
    return _terms(" ".join([row["title"], row["holder"], row["description"], *row.get("qualifiers", ()),
                            *(link.get("role", "") + " " + link.get("qualifier", "") for link in row["links"])]))


def _source_families(source_manifest):
    """A declared common lineage is a contextual cue, never proof of common support."""
    parents = {source["id"]: source.get("parent") or source.get("parent_id") for source in source_manifest}
    families = {}
    for source_id in parents:
        root = source_id
        visited = set()
        while parents.get(root) and root not in visited:
            visited.add(root)
            root = parents[root]
        families[source_id] = root
    return families


def _related_readings(readings, detailed, source_manifest, *, broaden, required_related_ids=(),
                      scoped_link_details=False):
    detailed_ids = {row["key"] for row in detailed}
    required = set(required_related_ids)
    if not required <= {row["key"] for row in readings}:
        raise ValueError("unknown_required_related_reading")
    required -= detailed_ids
    titles = {row["title"].casefold() for row in detailed}
    support = {anchor["support_id"] for row in detailed for anchor in row["evidence"]}
    links = {link["target"] for row in detailed for link in row["links"]}
    regions = {row["source_region"] for row in detailed}
    families = _source_families(source_manifest)
    detail_sources = {anchor["source_id"] for row in detailed for anchor in row["evidence"]}
    detail_families = {families.get(source, source) for source in detail_sources}
    detail_spans = {}
    for row in detailed:
        for anchor in row["evidence"]:
            detail_spans.setdefault(anchor["source_id"], []).append((anchor["start"], anchor["end"]))
    terms_by_key = {row["key"]: _reading_terms(row) for row in readings}
    frequencies = Counter(term for terms in terms_by_key.values() for term in terms)
    detail_terms = set().union(*(terms_by_key[row["key"]] for row in detailed))
    # Terms occurring in most readings provide little evidence of a specific
    # shared referent. Rare words can expose distant links despite absent title matches.
    rare_limit = max(2, len(readings) // 5)
    candidates = []
    for index, row in enumerate(readings):
        if row["key"] in detailed_ids:
            continue
        linked = row["key"] in links or any(link["target"] in detailed_ids for link in row["links"])
        if linked and not scoped_link_details:
            required.add(row["key"])
        shared = any(anchor["support_id"] in support for anchor in row["evidence"])
        same_title = row["title"].casefold() in titles
        overlap = terms_by_key[row["key"]] & detail_terms
        rare = sum(1 for term in overlap if frequencies[term] <= rare_limit)
        same_region = row["source_region"] in regions
        near = False
        same_family = False
        for anchor in row["evidence"]:
            source = anchor["source_id"]
            same_family |= families.get(source, source) in detail_families
            near |= any(first <= anchor["end"] + 1200 and anchor["start"] <= last + 1200
                        for first, last in detail_spans.get(source, ()))
        score = (140 * linked + 120 * shared + 100 * same_title + min(rare, 18) * 5
                 + min(len(overlap), 12) + 12 * near + 8 * same_region + 5 * same_family)
        # Direct graph edges, exact shared support and title matches are strong
        # cues. Include lower-ranked nearby and cross-source context as capacity allows.
        candidates.append((score, index, row))
    candidates.sort(key=lambda item: (item[2]["key"] not in required, -item[0], item[1]))
    chosen = []
    budget = 32000 if broaden else 12000
    optional_floor = 16000 if broaden else 6000
    maximum = 40 if broaden else 20
    mandatory_bytes = optional_bytes = optional_count = 0
    for score, _, row in candidates:
        size = _size(compact_reading_batch([row], source_manifest))
        if row["key"] in required:
            chosen.append(row)
            mandatory_bytes += size
            continue
        # Known relationships must not crowd out the discovery of potential
        # new connections. Preserve a bounded optional allowance of its own.
        if score == 0 and optional_count >= 2 and not broaden:
            break
        if optional_count >= max(4, maximum - len(required)):
            break
        if optional_bytes + size > max(optional_floor, budget - mandatory_bytes) and (chosen or optional_count):
            continue
        chosen.append(row)
        optional_bytes += size
        optional_count += 1
    return chosen


def _scoped_findings(items, detailed_ids, relevant_ids, *, connection=False, broaden=False):
    columns = (["readings", "commitment", "relationship_excerpt"] if connection else
               ["route", "reading_ids", "action", "requires_recheck", "reread_reading_ids", "trigger_excerpt"])
    rows = []
    candidates = []
    required = set()
    for index, item in enumerate(items):
        ids = item.get("readings" if connection else "reading_ids", [])
        if connection:
            cells = [ids, item.get("commitment"), item.get("relationship", "")[:100]]
        else:
            cells = [item.get("route"), ids, item.get("action"), item.get("requires_recheck"),
                     item.get("reread_reading_ids", []), item.get("trigger", "")[:60]]
        rows.append([index, *cells])
        all_ids = set(ids) | set(item.get("reread_reading_ids", []))
        score = 4 * len(detailed_ids & all_ids) + len(relevant_ids & all_ids)
        if score or not ids:
            candidates.append((score + (1 if not ids else 0), index, {"index": index, **item}))
        if detailed_ids & all_ids or not ids:
            required.add(index)
    details = _bounded_details(candidates, 28000 if broaden else 10000, required=required)
    return {"index": {"columns": ["index", *columns], "rows": rows}, "details": details,
            "omitted_detail_count": len(items) - len(details)}


def _bounded_details(candidates, budget, *, required=()):
    """Keep exact highest-ranked details within the request's context allowance."""
    candidates.sort(key=lambda candidate: (candidate[1] not in required, -candidate[0], candidate[1]))
    selected = []
    used = 0
    for _, index, row in candidates:
        size = _size(row)
        if index not in required and selected and used + size > budget:
            continue
        selected.append(row)
        used += size
    return selected


def _earlier_context(earlier, selected, detailed_ids, *, broaden, required_candidate_ids=()):
    selected_ids = {row["key"] for row in selected} | detailed_ids
    selected_titles = {row["title"].casefold() for row in selected}
    detail_terms = set().union(*(_reading_terms(row) for row in selected if row["key"] in detailed_ids))
    primary_titles = {row["title"].casefold() for row in selected if row["key"] in detailed_ids}
    directly_related = {row["key"] for row in earlier if selected_ids.intersection(row.get("reading_ids", []))
                        or row["title"].casefold() in selected_titles
                        or len(_terms(row["title"]) & detail_terms) >= 2}
    linked = {link["target"] for row in earlier if row["key"] in directly_related for link in row.get("links", ())}
    groups = {row["group"] for row in earlier if row["key"] in directly_related and row.get("group")}
    prerequisites = {key for row in earlier if row["key"] in directly_related for key in row.get("requires", ())}
    rows = []
    candidates = []
    required = set()
    required_keys = set(required_candidate_ids)
    if required_keys - {row["key"] for row in earlier}:
        raise ValueError("unknown_required_candidate_detail")
    for index, row in enumerate(earlier):
        ids = row.get("reading_ids", [])
        time = row.get("time", {})
        rows.append([row["key"], row["kind"], row["title"], row["commitment"], row.get("holder", ""), ids,
                     [time.get("domain"), time.get("lower"), time.get("upper"), time.get("exact"), time.get("description", "")[:80]],
                     row.get("target", ""), row.get("canonical_ref", ""),
                     [[link["relation"], link["target"]] for link in row.get("links", ())],
                     row.get("requires", []), row.get("group", "")])
        connected = (row["key"] in linked or any(link["target"] in directly_related for link in row.get("links", ())) or
                     row.get("group") in groups or row["key"] in prerequisites or
                     bool(directly_related.intersection(row.get("requires", ()))))
        score = (50 * len(detailed_ids.intersection(ids)) + 25 * (row["title"].casefold() in primary_titles)
                 + 10 * len(selected_ids.intersection(ids)) + 8 * (row["title"].casefold() in selected_titles)
                 + min(len(_terms(row["title"]) & detail_terms), 6) + 4 * connected)
        if row["key"] in directly_related or connected or row["key"] in required_keys:
            # No earlier raw anchors are eligible evidence for this partition.
            detail = {key: value for key, value in row.items() if key != "evidence_ids"}
            candidates.append((score, index, detail))
        if detailed_ids.intersection(ids) or row["title"].casefold() in primary_titles or row["key"] in required_keys:
            required.add(index)
    details = _bounded_details(candidates, 40000 if broaden else 14000, required=required)
    return {"index": {"columns": ["key", "kind", "title", "commitment", "holder", "reading_ids",
                                   "time(domain,lower,upper,exact,description_excerpt)", "target", "canonical_ref",
                                   "links(relation,target)", "requires", "group"], "rows": rows},
            "details": details, "omitted_detail_count": len(earlier) - len(details)}


def compact_incremental_global_context(candidates, affected_candidate_ids=(), new_candidate_ids=(), *,
                                       required_candidate_ids=(), include_direct_boundary=True):
    """Build a complete directory and exact scoped candidate detail for global review.

    Every link keeps its ordered relation, target, role and qualifier. Only
    empty role/qualifier pairs are implicit. Attribute field/polarity summaries
    are intentionally partial; detailed rows preserve every supplied field.
    Direct candidate links/dependencies, joint groups and competing exact saved
    identities are one-hop boundary context. External saved link targets stay
    visible in the directory and are not mistaken for candidate identities.
    """
    candidates = list(candidates)
    keys = [row.get("key") for row in candidates]
    if any(not isinstance(key, str) or not key for key in keys) or len(set(keys)) != len(keys):
        raise ValueError("invalid_incremental_candidate_identity")
    known = set(keys)
    affected, new, required = map(set, (affected_candidate_ids, new_candidate_ids, required_candidate_ids))
    if (affected | new | required) - known:
        raise ValueError("unknown_incremental_candidate_detail")
    if any(set(row.get("requires", [])) - known for row in candidates):
        raise ValueError("unknown_incremental_candidate_dependency")

    primary = affected | new
    by_key = dict(zip(keys, candidates))
    primary_rows = [by_key[key] for key in primary]

    def endpoints(row):
        return {link["target"] for link in row.get("links", [])} | set(row.get("requires", []))

    linked = set().union(*(endpoints(row) for row in primary_rows)) & known
    groups = {row["group"] for row in primary_rows if row.get("group")}
    saved_targets = {row["target"] for row in primary_rows if row.get("target")}
    canonical_targets = {row["canonical_ref"] for row in primary_rows if row.get("canonical_ref")}
    boundary = (linked | {row["key"] for row in candidates if endpoints(row) & primary or
        row.get("group") in groups or row.get("target") in saved_targets or row.get("canonical_ref") in canonical_targets}) - primary
    detailed_ids = primary | required | (boundary if include_direct_boundary else set())
    rows, details = [], []
    for row in candidates:
        links = row.get("links", [])
        time = row.get("time", {})
        rows.append([row["key"], row["kind"], row["title"], row["commitment"], row.get("holder", ""),
            row.get("reading_ids", []),
            [time.get("domain"), time.get("lower"), time.get("upper"), time.get("exact"), time.get("description", "")[:80]],
            row.get("target", ""), row.get("canonical_ref", ""),
            [[link["relation"], link["target"]] for link in links], row.get("requires", []), row.get("group", ""),
            row.get("operation"), [[index, link["role"], link["qualifier"]] for index, link in enumerate(links)
                                   if link["role"] or link["qualifier"]],
            [[attribute["field"], attribute["polarity"]] for attribute in row.get("attributes", [])]])
        if row["key"] in detailed_ids:
            details.append(row)
    return deepcopy({"index": {"columns": ["key", "kind", "title", "commitment", "holder", "reading_ids",
        "time(domain,lower,upper,exact,description_excerpt)", "target", "canonical_ref", "links(relation,target)",
        "requires", "group", "operation", "link_details(index,role,qualifier)", "attributes(field,polarity)"], "rows": rows},
        "details": details, "omitted_detail_count": len(candidates) - len(details),
        "boundary_detail_count": len(boundary & detailed_ids), "boundary_detail_omitted_count": len(boundary - detailed_ids)})


def compact_partition_context(readings, detailed, source_manifest, earlier_proposals=(), intermediate=None,
                              previous_feedback=(), *, broaden=False, required_related_ids=(), required_candidate_ids=(),
                              scoped_link_details=False):
    """Keep complete global identities while selecting detail for one partition."""
    related = _related_readings(readings, detailed, source_manifest, broaden=broaden,
                                required_related_ids=required_related_ids, scoped_link_details=scoped_link_details)
    data = compact_reading_batch([*detailed, *related], source_manifest)
    data["related_readings"] = data["readings"][len(detailed):]
    data["readings"] = data["readings"][:len(detailed)]
    data["session_index"] = compact_readings_index(readings, excerpt_chars=0, source_ids=data["source_ids"])
    data["related_detail_omitted_count"] = len(readings) - len(detailed) - len(related)
    selected = [*detailed, *related]
    detail_ids = {row["key"] for row in detailed}
    selected_ids = {row["key"] for row in selected}
    data["earlier_proposals"] = _earlier_context(earlier_proposals, selected, detail_ids, broaden=broaden,
                                                required_candidate_ids=required_candidate_ids)
    if intermediate is not None:
        data["intermediate_interpretation"] = {**intermediate,
            "connections": _scoped_findings(intermediate.get("connections", []), detail_ids, selected_ids,
                                            connection=True, broaden=broaden),
            "feedback": _scoped_findings(intermediate.get("feedback", []), detail_ids, selected_ids, broaden=broaden)}
    if previous_feedback:
        data["previous_feedback"] = _scoped_findings(previous_feedback, detail_ids, selected_ids, broaden=broaden)
    return data


_WORKSPACE_FIELDS = {
    "records": ("id", "kind", "payload", "revision", "canonical_id", "canonical_kind", "reviewed_changes", "write_reserved"),
    "wiki_catalog": ("id", "kind", "title", "record_type", "overview", "description", "summary", "date_precision",
                     "tick", "start_tick", "end_tick", "write_reserved"),
    "rejected": ("id", "kind", "payload", "source_ids", "meaning_signature", "context_signature"),
}


def _workspace_snapshot(context):
    """Accept the same selected current fields that services.permitted_context supplies."""
    selected = {section: [{key: row[key] for key in fields if key in row} for row in context.get(section, [])]
                for section, fields in _WORKSPACE_FIELDS.items()}
    for row in selected["records"]:
        if "reviewed_changes" in row:
            changes = row["reviewed_changes"]
            row["reviewed_changes"] = {key: changes[key] for key in ("fields", "removed_attributes", "changed_attributes")
                                       if key in changes}
    browsing = context.get("browsing_context")
    if browsing:
        allowed = next((row for row in selected["wiki_catalog"] if row["id"] == browsing.get("id")), None)
        if allowed:
            selected["browsing_context"] = {**allowed, **({"meaning": browsing["meaning"]} if "meaning" in browsing else {})}
    if "context_scope" in context:
        selected["context_scope"] = context["context_scope"]
    return selected


def _workspace_name(row):
    return row.get("payload", {}).get("title", row.get("title", ""))


def _workspace_links(row):
    return row.get("payload", {}).get("links", [])


def _workspace_text(row):
    payload = row.get("payload", row)
    return " ".join(str(payload[key]) for key in ("title", "holder", "description", "overview", "summary", "qualifiers",
                                                   "classifications", "attributes", "alternatives", "links") if key in payload)


def _normalized_phrase(text):
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def _workspace_cues(readings):
    titles = {_normalized_phrase(row["title"]) for row in readings}
    ids = {link["target"] for row in readings for link in row.get("links", [])}
    text = " ".join(_workspace_text(row) for row in readings)
    text += " " + " ".join(anchor.get("quote", "") for row in readings for anchor in row.get("evidence", [])
                            if isinstance(anchor, dict))
    return titles, ids, " " + _normalized_phrase(text) + " ", text, _terms(text)


def _direct_workspace_match(row, cues):
    titles, ids, phrases, raw, _ = cues
    title = _normalized_phrase(_workspace_name(row))
    if title and (title in titles or (title not in _COMMON_WORDS and " " + title + " " in phrases)):
        return True
    return any(identifier and (identifier in ids or re.search(r"(?<![\w-])" + re.escape(identifier) + r"(?![\w-])", raw))
               for identifier in (row["id"], row.get("canonical_id")))


def _workspace_indices(context):
    records = [[row["id"], row["kind"], _workspace_name(row), row["payload"].get("commitment"), row["revision"],
                row.get("canonical_id"), row.get("canonical_kind"),
                [[link["relation"], link["target"]] for link in _workspace_links(row)], row.get("reviewed_changes", {}),
                row["payload"].get("holder", ""), [row["payload"].get("time", {}).get(key) for key in ("domain", "lower", "upper", "exact")]]
               for row in context["records"]]
    wiki = [[row["id"], row["kind"], _workspace_name(row), row.get("record_type"), row.get("date_precision"),
             row.get("tick"), row.get("start_tick"), row.get("end_tick")] for row in context["wiki_catalog"]]
    rejected = [[row["id"], row["kind"], _workspace_name(row), row["payload"].get("commitment"),
                 row.get("meaning_signature"), row.get("context_signature"),
                 [[link["relation"], link["target"]] for link in _workspace_links(row)], row["payload"].get("description", "")[:100]]
                for row in context["rejected"]]
    return {"record_index": {"columns": ["id", "kind", "title", "commitment", "revision", "canonical_id", "canonical_kind",
                                          "links(relation,target)", "reviewed_changes", "holder", "time(domain,lower,upper,exact)"],
                             "rows": records},
            "wiki_catalog_index": {"columns": ["id", "kind", "title", "record_type", "date_precision", "tick",
                                                "start_tick", "end_tick"], "rows": wiki},
            "rejection_index": {"columns": ["id", "kind", "title", "commitment", "meaning_signature", "context_signature",
                                             "links(relation,target)", "description_excerpt"], "rows": rejected}}


def compact_workspace_context(context, detailed, related_readings=(), *, broaden=False, required_ids=()):
    """Scope detail inside the authorized workspace snapshot without changing its identity set."""
    authorized = _workspace_snapshot(context)
    required_ids = set(required_ids)
    if not required_ids <= {row["id"] for section in _WORKSPACE_FIELDS for row in authorized[section]}:
        raise ValueError("unknown_required_workspace_identity")
    if _size(authorized) <= 16000:
        return authorized
    primary = _workspace_cues(detailed)
    related = _workspace_cues(related_readings)
    entries = [(section, row) for section in _WORKSPACE_FIELDS for row in authorized[section]]
    entry_terms = [_terms(_workspace_text(row)) for _, row in entries]
    frequencies = Counter(term for terms in entry_terms for term in terms)
    rare_limit = max(2, len(entries) // 5)
    browsing_id = authorized.get("browsing_context", {}).get("id")
    direct = {index for index, (_, row) in enumerate(entries)
              if row["id"] in required_ids or browsing_id == row["id"] or
              _direct_workspace_match(row, primary) or _direct_workspace_match(row, related)}
    direct_ids = {identifier for index in direct for identifier in (entries[index][1]["id"], entries[index][1].get("canonical_id"))
                  if identifier}
    # A direct match may be a draft reference to a catalog identity or vice versa.
    direct.update(index for index, (_, row) in enumerate(entries)
                  if row["id"] in direct_ids or row.get("canonical_id") in direct_ids)
    direct_ids.update(entries[index][1]["id"] for index in direct)
    linked_targets = {link["target"] for index in direct for link in _workspace_links(entries[index][1])}
    candidates = []
    for index, (section, row) in enumerate(entries):
        matches = primary[4] & entry_terms[index]
        context_matches = related[4] & entry_terms[index]
        rare = sum(1 for term in matches if frequencies[term] <= rare_limit)
        context_rare = sum(1 for term in context_matches if frequencies[term] <= rare_limit)
        title_matches = _terms(_workspace_name(row)) & (primary[4] | related[4])
        linked = (row["id"] in linked_targets or row.get("canonical_id") in linked_targets or
                  any(link["target"] in direct_ids for link in _workspace_links(row)))
        score = (100 * (index in direct) + 45 * linked + min(rare, 12) * 4 + min(context_rare, 9) * 2
                 + min(len(title_matches), 5) * 4)
        if index in direct or linked or rare >= 2 or context_rare >= 2 or len(title_matches) >= 2:
            candidates.append((score, index, {"section": section, "row": row}))
    chosen = _bounded_details(candidates, 70000 if broaden else 26000, required=direct)
    retained = {section: set() for section in _WORKSPACE_FIELDS}
    for item in chosen:
        retained[item["section"]].add(item["row"]["id"])
    # Preserve all selected IDs in deterministic storage order. Identical names
    # remain separate; selecting one must never silently hide another.
    data = {section: [row for row in authorized[section] if row["id"] in retained[section]] for section in _WORKSPACE_FIELDS}
    data.update(_workspace_indices(authorized))
    data["omitted_detail_counts"] = {section: len(authorized[section]) - len(data[section]) for section in _WORKSPACE_FIELDS}
    if "browsing_context" in authorized:
        data["browsing_context"] = authorized["browsing_context"]
    if "context_scope" in authorized:
        data["context_scope"] = authorized["context_scope"]
    return data
