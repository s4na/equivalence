"""Small directed graphs keyed by module or definition name."""

Graph = dict[str, set[str]]


def reverse(edges: Graph) -> Graph:
    callers = {name: set() for name in edges}
    for name, targets in edges.items():
        for target in targets:
            callers[target].add(name)
    return callers


def reachable(edges: Graph, start: str) -> set[str]:
    seen = set()
    pending = [start]
    while pending:
        node = pending.pop()
        if node not in seen:
            seen.add(node)
            pending.extend(edges[node] - seen)
    return seen


def cycle_edges(edges: Graph) -> set[tuple[str, str]]:
    """An edge is cyclic if its destination can reach its source."""
    callers = reverse(edges)
    cycles = set()
    for name, targets in edges.items():
        for target in targets & reachable(callers, name):
            cycles.add((name, target))
    return cycles


def group_count(edges: Graph) -> int:
    """Count connected components ignoring reference direction."""
    callers = reverse(edges)
    undirected = {name: targets | callers[name] for name, targets in edges.items()}
    remaining = set(edges)
    count = 0
    while remaining:
        remaining -= reachable(undirected, next(iter(remaining)))
        count += 1
    return count
