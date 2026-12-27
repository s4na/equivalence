"""Shared graph stages, checked edges and breadth-first paths."""

from collections import deque

from .model import require

SERVICES = ("mysql", "search", "cache")
STAGES = ("request", "application", *SERVICES, "response")
DATA = {"argument", "data", "result", "member"}


def read_edges(graph):
    size = len(graph["nodes"])
    require(size > 0, "empty graph")
    for link in graph["edges"]:
        a, b = link["from"], link["to"]
        require(all(type(i) is int and 0 <= i < size for i in (a, b)), "invalid edge")
        yield a, b, link["kind"], link.get("label", "")


def walk(adj, start):
    prev = {start: None}
    queue = deque([start])
    while queue:
        pos = queue.popleft()
        for dest in adj.get(pos, ()):
            if dest not in prev:
                prev[dest] = pos
                queue.append(dest)
    return prev


def path(prev, end):
    trail = [end]
    while prev[trail[-1]] is not None:
        trail.append(prev[trail[-1]])
    return trail[::-1]
