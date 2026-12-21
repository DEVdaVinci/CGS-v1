"""Deterministic local grouping for independently mapped grounded readings."""
from collections import defaultdict
from itertools import combinations

from .compact import plan_compact_batches


def _locations(readings, source_manifest, source_windows):
    source_order = {source["id"]: index for index, source in enumerate(source_manifest)}
    windows = {}
    for window in source_windows:
        value = (window["source_id"], window["start"], window["end"])
        if windows.setdefault(window["ordinal"], value) != value:
            raise ValueError("inconsistent_parallel_source_window")

    def source_key(source):
        return source_order.get(source, len(source_order)), source

    positions, families = {}, {}
    stages = {"extract": 0, "audit": 1, "recheck": 2}
    for row in readings:
        anchors = sorted((*source_key(anchor["source_id"]), anchor["start"], anchor["end"])
                         for anchor in row["evidence"])
        if not anchors:
            raise ValueError("missing_parallel_reading_evidence")
        region = row.get("source_region")
        window = windows.get(region)
        if window is not None:
            source, start, end = window
            family = (*source_key(source), start, end)
        else:
            # The precise anchor still gives a stable physical ordering when no
            # source window manifest was supplied. Do not invent window bounds.
            family = (*anchors[0][:2], -1, -1)
        key = row["key"]
        families[key] = family
        positions[key] = (family, anchors[0], tuple(anchors), stages.get(row.get("reading_stage"), 3), key)
    return positions, families


def _evidence_pairs(readings):
    by_support, by_source = defaultdict(set), defaultdict(list)
    for row in readings:
        key = row["key"]
        for anchor in row["evidence"]:
            by_support[anchor["support_id"]].add(key)
            by_source[anchor["source_id"]].append((anchor["start"], anchor["end"], key))
    shared = {pair for keys in by_support.values() for pair in combinations(sorted(keys), 2)}
    overlap = set()
    for spans in by_source.values():
        active = []
        for start, end, key in sorted(spans):
            active = [(last, other) for last, other in active if last > start]
            if end > start:
                overlap.update(tuple(sorted((key, other))) for _, other in active if other != key)
                active.append((end, key))
    return shared, overlap


def _order(readings, positions, shared, overlap):
    rows = {row["key"]: row for row in readings}
    if len(rows) != len(readings):
        raise ValueError("duplicate_parallel_reading_key")
    neighbours = defaultdict(set)
    for first, second in shared | overlap:
        neighbours[first].add(second)
        neighbours[second].add(first)
    remaining, ordered = set(rows), []
    for key in sorted(rows, key=positions.__getitem__):
        if key not in remaining:
            continue
        remaining.remove(key)
        component = [key]
        for member in component:
            linked = remaining & neighbours[member]
            remaining.difference_update(linked)
            component.extend(linked)
        ordered.extend(rows[member] for member in sorted(component, key=positions.__getitem__))
    return ordered


def order_parallel_readings(readings, source_manifest, *, source_windows=()):
    """Group exact overlap/support and source windows without changing any row."""
    rows = list(readings)
    positions, _ = _locations(rows, source_manifest, source_windows)
    shared, overlap = _evidence_pairs(rows)
    return _order(rows, positions, shared, overlap)


def _sizing_rows(rows):
    """Use the same short model handles as ordinary reading references."""
    keys = {row["key"]: f"R{index}" for index, row in enumerate(rows, 1)}
    evidence, support = {}, {}
    for row in rows:
        for anchor in row["evidence"]:
            evidence.setdefault(anchor["id"], f"E{len(evidence) + 1}")
            support.setdefault(anchor["support_id"], f"S{len(support) + 1}")
    return [{**row, "key": keys[row["key"]],
             "links": [{**link, "target": keys.get(link["target"], link["target"])} for link in row["links"]],
             "evidence": [{**anchor, "id": evidence[anchor["id"]], "support_id": support[anchor["support_id"]]}
                          for anchor in row["evidence"]]} for row in rows]


def _cut_costs(ordered, shared, overlap, families):
    indices = {row["key"]: index for index, row in enumerate(ordered)}
    intervals = defaultdict(list)
    for key, index in indices.items():
        intervals[families[key]].append(index)
    windows = [(min(group), max(group)) for group in intervals.values() if len(group) > 1]

    def crossings(bounds):
        differences = [0] * (len(ordered) + 2)
        for first, last in bounds:
            if first != last:
                differences[first + 1] += 1
                differences[last + 1] -= 1
        result = []
        total = 0
        for difference in differences[:-1]:
            total += difference
            result.append(total)
        return result

    return list(zip(crossings((min(indices[a], indices[b]), max(indices[a], indices[b])) for a, b in shared),
                    crossings((min(indices[a], indices[b]), max(indices[a], indices[b])) for a, b in overlap - shared),
                    crossings(windows)))


def plan_parallel_batches(readings, source_manifest, *, source_windows=(), max_readings=30, max_chars=60000, packed=True):
    """Return ordered original rows and ordinary bounded contiguous ranges.

    Preserve the minimum feasible batch count for this order. Prefer keeping
    shared evidence, physical overlaps and source windows together. Small
    independent batches may be avoided within a bounded affinity tradeoff.
    A single over-budget reading follows the usual singleton behavior.
    """
    rows = list(readings)
    positions, families = _locations(rows, source_manifest, source_windows)
    shared, overlap = _evidence_pairs(rows)
    ordered = _order(rows, positions, shared, overlap)
    sizing = _sizing_rows(ordered)
    # Use the established compact size accounting, including locally repeated
    # evidence locators. No expanded count or tail allowance is enabled.
    if not ordered:
        return ordered, plan_compact_batches([], source_manifest, max_readings=max_readings, max_chars=max_chars, packed=packed)
    costs = _cut_costs(ordered, shared, overlap, families)
    size = len(ordered)
    limits = [start + plan_compact_batches(sizing[start:start + max_readings], source_manifest,
        max_readings=max_readings, max_chars=max_chars, packed=packed)[0][1] for start in range(size)]

    def choose(minimum):
        best = [(0, 0, 0, 0, 0, 0)] * (size + 1)
        next_end = [0] * size
        for start in range(size - 1, -1, -1):
            options = []
            for end in range(start + 1, limits[start] + 1):
                count, tiny, support_cuts, overlap_cuts, window_cuts, squares = best[end]
                support_cost, overlap_cost, window_cost = costs[end]
                length = end - start
                score = (count + 1, tiny + int(length < minimum), support_cuts + support_cost,
                         overlap_cuts + overlap_cost, window_cuts + window_cost, squares + length * length)
                options.append((score, -end))
            best[start], inverse_end = min(options)
            next_end[start] = -inverse_end
        ranges = []
        start = 0
        while start < size:
            end = next_end[start]
            ranges.append((start, end))
            start = end
        return best[0], ranges

    strict, ranges = choose(0)
    minimum = min(8, max(1, max_readings // 4), size // strict[0])
    tiny = sum(end - start < minimum for start, end in ranges)
    if tiny:
        balanced, candidate = choose(minimum)
        # Avoid a tiny independent request when possible within the same number
        # of calls, allowing only a small increase in actual evidence cuts.
        if (balanced[0] == strict[0] and balanced[1] < tiny and
                balanced[2] <= strict[2] + max(2, len(shared) // 20) and
                balanced[3] <= strict[3] + max(3, len(overlap - shared) // 20)):
            ranges = candidate
    return ordered, ranges
