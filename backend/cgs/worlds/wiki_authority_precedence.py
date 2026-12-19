"""Bounded effective-predecessor evaluation, independent of storage and time."""
from collections import deque

from .wiki_work_budget import charge_nodes


class PrecedenceProfileExceeded(ValueError):
    pass


def effective_clauses(applicability, edges):
    """Edges are (overriding, displaced, guards).

    A displaced clause exerts no override. A priority declaration can guard an
    edge between two other clauses. Unknown applicability is never guessed.
    Return unresolved cycles separately; independent clauses retain results.
    """
    if len(applicability) > 512 or len(edges) > 1024:
        raise PrecedenceProfileExceeded("The authority graph exceeds 512 clauses or 1024 edges.")
    if any(value is not None and type(value) is not bool for value in applicability.values()):
        raise ValueError("Clause applicability must be Boolean or explicitly unresolved.")
    incoming = {node: [] for node in applicability}
    affected = {node: set() for node in applicability}
    normalized = set()
    factors_count = 0
    for source, target, guards in edges:
        charge_nodes()
        guard = tuple(sorted(set(guards)))
        factors_count += 1 + len(guard)
        if factors_count > 4096:
            raise PrecedenceProfileExceeded("The authority graph exceeds its 4096 edge-factor profile.")
        if any(node not in applicability for node in (source, target, *guard)):
            raise ValueError("Every precedence endpoint and guard requires a declared clause.")
        normalized.add((source, target, guard))
    for source, target, guards in sorted(normalized):
        factors = tuple(sorted({source, *guards}))
        incoming[target].append(factors)
        for parent in factors:
            affected[parent].add(target)
    effective = {node: False if value is False else None for node, value in applicability.items()}
    queue = deque(sorted(applicability))
    queued = set(queue)
    while queue:
        node = queue.popleft()
        queued.remove(node)
        charge_nodes()
        if effective[node] is not None:
            continue
        blocks = []
        for factors in incoming[node]:
            charge_nodes()
            states = [effective[parent] for parent in factors]
            blocks.append(False if False in states else True if all(value is True for value in states) else None)
        value = False if True in blocks else True if applicability[node] is True and all(value is False for value in blocks) else None
        if value is None:
            continue
        effective[node] = value
        for child in sorted(affected[node]):
            if child not in queued:
                queue.append(child)
                queued.add(child)
    unknown = {node for node, state in effective.items() if state is None}
    graph = {node: set() for node in unknown}
    reverse = {node: set() for node in unknown}
    for target in unknown:
        for factors in incoming[target]:
            if any(effective[parent] is False for parent in factors):
                continue
            for parent in factors:
                if parent in unknown:
                    graph[parent].add(target)
                    reverse[target].add(parent)
    # Charge a bounded traversal before doing it, so exhaustion cannot return a
    # partial cycle inventory as a completed graph result.
    charge_nodes(5 * len(unknown) + 5 * sum(map(len, graph.values())))
    conditional = {node for node in unknown if applicability[node] is None}
    pending = list(conditional)
    while pending:
        node = pending.pop()
        added = graph[node] - conditional
        conditional.update(added)
        pending.extend(added)
    seen, order = set(), []
    for node in sorted(unknown):
        pending = [(node, False)]
        while pending:
            current, finished = pending.pop()
            if finished:
                order.append(current)
            elif current not in seen:
                seen.add(current)
                pending.append((current, True))
                pending.extend((child, False) for child in sorted(graph[current], reverse=True) if child not in seen)
    seen, cycles = set(), []
    for node in reversed(order):
        if node in seen:
            continue
        component, pending = set(), [node]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            component.add(current)
            pending.extend(reverse[current] - seen)
        if len(component) > 1 or node in graph[node]:
            cycles.append({"clauses": sorted(component),
                "conditional": bool(component & conditional)})
    cycle_affected = {node for row in cycles for node in row["clauses"]}
    pending = list(cycle_affected)
    while pending:
        node = pending.pop()
        added = graph[node] - cycle_affected
        cycle_affected.update(added)
        pending.extend(added)
    return {"effective": effective, "cycles": sorted(cycles, key=lambda row: row["clauses"]),
        "cycle_affected": sorted(cycle_affected),
        "unresolved": sorted(unknown)}
