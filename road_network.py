"""Reference routes along the supplied OSM road geometry."""

from collections import defaultdict
from heapq import heappop, heappush
from math import ceil, floor, inf

from dispatch import distance


RESTRICTED = {"private", "no", "delivery", "destination", "customers", "agricultural", "forestry"}
WALK_EXCLUDED = {"motorway", "motorway_link", "trunk", "trunk_link"}
BIN = .002


def bucket(lat, lng):
    return floor(lat / BIN), floor(lng / BIN)


class RoadNetwork:
    def __init__(self, segments, walking=False):
        self.edges = defaultdict(dict)
        self.bins = defaultdict(list)
        for segment in segments.values():
            grade = segment["road_class"]
            if segment.get("access") in RESTRICTED or (walking and grade in WALK_EXCLUDED):
                continue
            geometry = segment.get("geometry")
            if not geometry or geometry["type"] not in {"LineString", "MultiLineString"}:
                continue
            reverse_only = not walking and segment.get("oneway") in {"-1", "reverse"}
            forward_only = not walking and (segment.get("oneway") in {"yes", "1", "true"} or
                                            (not segment.get("oneway") and grade in {"motorway", "motorway_link"}))
            groups = [geometry["coordinates"]] if geometry["type"] == "LineString" else geometry["coordinates"]
            for line in groups:
                self.add_line(line, reverse_only, forward_only)
        for node in self.edges:
            self.bins[bucket(*node)].append(node)

    def add_line(self, line, reverse_only, forward_only):
        for (x0, y0), (x1, y1) in zip(line, line[1:]):
            # Subdivide long geometry edges to improve snapping between mapped vertices.
            count = max(1, ceil(distance(y0, x0, y1, x1) / .055))
            a = round(y0, 6), round(x0, 6)
            for i in range(1, count + 1):
                b = round(y0 + i * (y1 - y0) / count, 6), round(x0 + i * (x1 - x0) / count, 6)
                if a == b:
                    continue
                cost = distance(*a, *b)
                self.edges.setdefault(a, {})
                self.edges.setdefault(b, {})
                if not reverse_only:
                    self.edges[a][b] = cost
                if not forward_only:
                    self.edges[b][a] = cost
                a = b

    def snap(self, point):
        row, column = bucket(*point)
        candidates = sorted((distance(*point, *node), node) for dy in range(-2, 3) for dx in range(-2, 3)
                            for node in self.bins.get((row + dy, column + dx), ()))
        if not candidates:
            return []
        limit = min(.18, candidates[0][0] + .032)
        return [(km, node) for km, node in candidates[:8] if km <= limit]

    def route(self, start, end):
        source, targets = self.snap(start), {node: cost for cost, node in self.snap(end)}
        if not source or not targets:
            return None
        parent = {}
        cost = {}
        frontier = []
        for km, node in source:
            cost[node] = km
            parent[node] = None
            heappush(frontier, (km + distance(*node, *end), km, node))
        best, last = inf, None
        while frontier:
            bound, km, node = heappop(frontier)
            if bound >= best:
                break
            if km != cost[node]:
                continue
            if node in targets and km + targets[node] < best:
                best, last = km + targets[node], node
            for neighbour, leg in self.edges[node].items():
                new = km + leg
                if new < cost.get(neighbour, inf):
                    cost[neighbour] = new
                    parent[neighbour] = node
                    heappush(frontier, (new + distance(*neighbour, *end), new, neighbour))
        if last is None:
            return None
        line = [last]
        while parent[line[-1]] is not None:
            line.append(parent[line[-1]])
        line.reverse()
        entry, exit = distance(*start, *line[0]), distance(*line[-1], *end)
        return {"line": line, "connectors": [[start, line[0]], [line[-1], end]],
                "road_km": max(0, best - entry - exit), "snap_km": entry + exit,
                "straight_km": distance(*start, *end)}
