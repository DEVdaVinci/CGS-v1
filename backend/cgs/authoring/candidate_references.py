"""Exact request-local aliases for previously persisted synthesis identities.

The alias table is deterministic and need not be transmitted to the model. It
is rebuilt from the same immutable candidate inventory for response decoding.
Only identity and reference fields are transformed; prose, grounding, saved
record targets and group identities retain their ordinary representation.
"""
from copy import deepcopy
import re

from .contracts import ContractError


CANDIDATE_REFERENCE_INSTRUCTIONS = (
    "Earlier candidate keys use exact request-local P handles. Copy those handles for "
    "candidate revision and augmentation targets, candidate link targets, prerequisites, "
    "reconciliation merges, additional links and joint group members. Saved record and "
    "canonical identities retain their own exact IDs. Choose distinct new record keys "
    "without the reserved P-followed-by-digits format. Never invent a prior candidate handle. "
)

_HANDLE = re.compile(r"P[0-9]+\Z")


def _remap(value, mapping):
    return mapping.get(value, value)


def _remap_links_and_dependencies(row, mapping):
    if "links" in row:
        for link in row["links"]:
            link["target"] = _remap(link["target"], mapping)
    if "requires" in row:
        row["requires"] = [_remap(key, mapping) for key in row["requires"]]


class CandidateReferences:
    """Build stable, one-to-one handles from the exact known prior rows."""

    def __init__(self, rows):
        keys = [row["key"] for row in rows]
        if any(not isinstance(key, str) or not key for key in keys) or len(set(keys)) != len(keys):
            raise ContractError("invalid_partition_identity")

        # Legacy keys already shaped like handles remain fixed points. This
        # avoids ambiguity between a stored identity and an assigned alias.
        self._encode = {key: key for key in keys if _HANDLE.fullmatch(key)}
        occupied = set(self._encode)
        number = 1
        for key in sorted(set(keys) - occupied):
            while f"P{number}" in occupied:
                number += 1
            self._encode[key] = f"P{number}"
            number += 1
        self._decode = {handle: key for key, handle in self._encode.items()}

    def encode_rows(self, rows):
        """Alias known earlier or reconciliation candidate names and edges."""
        return self._remap_rows(rows, self._encode)

    def decode_rows(self, rows):
        """Recover the exact ordinary candidate inventory for verification."""
        return self._remap_rows(rows, self._decode)

    @staticmethod
    def _remap_rows(rows, mapping):
        result = deepcopy(list(rows))
        for row in result:
            row["key"] = _remap(row["key"], mapping)
            _remap_links_and_dependencies(row, mapping)
        return result

    def encode_targets(self, targets):
        """Alias candidate identities in incremental scope, in original order."""
        return [_remap(key, self._encode) for key in targets]

    def decode_targets(self, targets):
        return [_remap(key, self._decode) for key in targets]

    def encode_context(self, context):
        """Alias final mapping input without changing selected detail rows."""
        return self._remap_context(context, self._encode)

    def decode_context(self, context):
        """Reconstruct ordinary mapping input after the transport is unpacked."""
        return self._remap_context(context, self._decode)

    def _remap_context(self, context, mapping):
        context = deepcopy(context)
        if "earlier_proposals" in context:
            earlier = context["earlier_proposals"]
            index = earlier["index"]
            columns = index["columns"]
            key_col = columns.index("key")
            link_col = columns.index("links(relation,target)")
            requires_col = columns.index("requires")
            for row in index["rows"]:
                row[key_col] = _remap(row[key_col], mapping)
                for link in row[link_col]:
                    link[1] = _remap(link[1], mapping)
                row[requires_col] = [_remap(key, mapping) for key in row[requires_col]]
            earlier["details"] = self._remap_rows(earlier["details"], mapping)
        if "proposals" in context:
            context["proposals"] = self._remap_rows(context["proposals"], mapping)
        if "direct_review" in context:
            for issue in context["direct_review"]["issues"]:
                issue["candidate_ids"] = [_remap(key, mapping) for key in issue["candidate_ids"]]
        if "structural_review" in context:
            for finding in context["structural_review"]["findings"]:
                finding["owner_key"] = _remap(finding["owner_key"], mapping)
                finding["target_key"] = _remap(finding["target_key"], mapping)
        if "seeded_review" in context:
            for hold in context["seeded_review"]["holds"]:
                hold["candidate_ids"] = [_remap(key, mapping) for key in hold["candidate_ids"]]
                issue = hold["issue"]
                for field in ("candidate_id", "owner", "target"):
                    if field in issue:
                        issue[field] = _remap(issue[field], mapping)
                if "link" in issue:
                    issue["link"]["target"] = _remap(issue["link"]["target"], mapping)
        scope = context.get("incremental_scope", {})
        if "affected_targets" in scope:
            scope["affected_targets"] = [_remap(key, mapping) for key in scope["affected_targets"]]
        return context

    def decode_partition(self, result):
        """Restore known prior keys before ordinary partition validation.

        Unknown handles are deliberately left intact, so existing grounding
        and graph checks reject them. New identities cannot occupy the alias
        namespace, even when the corresponding handle is unassigned.
        """
        result = deepcopy(result)
        for record in result.get("records", []):
            if _HANDLE.fullmatch(record["key"]):
                raise ContractError("invalid_partition_identity")
            _remap_links_and_dependencies(record, self._decode)
        for augmentation in result.get("augmentations", []):
            augmentation["target"] = _remap(augmentation["target"], self._decode)
            _remap_links_and_dependencies(augmentation, self._decode)
        for revision in result.get("revisions", []):
            revision["target"] = _remap(revision["target"], self._decode)
            _remap_links_and_dependencies(revision["changes"], self._decode)
        return result

    def decode_reconciliation(self, result):
        """Restore prior keys in reconciliation endpoints and joint members."""
        result = deepcopy(result)
        for item in result.get("identity_merges", []):
            item["from"] = _remap(item["from"], self._decode)
            item["to"] = _remap(item["to"], self._decode)
        for item in result.get("additional_links", []):
            item["from"] = _remap(item["from"], self._decode)
            item["link"]["target"] = _remap(item["link"]["target"], self._decode)
        for item in result.get("joint_groups", []):
            item["members"] = [_remap(key, self._decode) for key in item["members"]]
        if "resynthesis_scope" in result:
            scope = result["resynthesis_scope"]
            scope["candidate_ids"] = [_remap(key, self._decode) for key in scope["candidate_ids"]]
        return result
