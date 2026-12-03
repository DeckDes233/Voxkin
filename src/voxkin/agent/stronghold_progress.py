from __future__ import annotations

import math
from dataclasses import dataclass


CORRIDOR_SEGMENT_STEPS = 12
CORRIDOR_MAX_CELLS = 256
CORRIDOR_MAX_STEPS = 512
SEARCH_RING = 24
MAX_RADIUS = 120


@dataclass(frozen=True)
class CorridorLedger:
    path: list[tuple]
    visited: list[tuple]
    parents: list[int | None]
    steps: int
    radius: int


def _coordinates(position: object) -> tuple[int | float, ...] | None:
    if not isinstance(position, dict):
        return None
    values = tuple(position.get(axis) for axis in "xyz")
    if not all(type(value) in {int, float} and abs(value) <= 30_000_000 for value in values):
        return None
    return values


def _waypoint(position: object) -> tuple[int | float, ...] | None:
    point = _coordinates(position)
    if point is None:
        return None
    x, y, z = point
    if type(x) is not int or type(z) is not int or not -64 <= y <= 320 or y * 2 != math.floor(y * 2):
        return None
    return point


def _adjacent(a: tuple, b: tuple) -> bool:
    return abs(a[0] - b[0]) + abs(a[2] - b[2]) == 1 and abs(a[1] - b[1]) <= 1


def _landed_at(position: object, point: tuple) -> bool:
    observed = _coordinates(position)
    return (observed is not None and math.floor(observed[0]) == point[0]
            and abs(observed[1] - point[1]) <= 0.08 and math.floor(observed[2]) == point[2])


def _ledger(raw: object) -> CorridorLedger | None:
    if not isinstance(raw, dict):
        return None
    path, visited, steps = raw.get("path"), raw.get("visited"), raw.get("steps")
    if not (type(steps) is int and 0 <= steps <= CORRIDOR_MAX_STEPS and isinstance(visited, list)
            and 1 <= len(visited) <= CORRIDOR_MAX_CELLS and isinstance(path, list) and 1 <= len(path) <= len(visited)):
        return None
    path = [_waypoint(point) for point in path]
    visited = [_waypoint(point) for point in visited]
    origin = _waypoint(raw.get("origin"))
    if origin is None or None in path or None in visited:
        return None
    if (path[0] != origin or visited[0] != origin or len(set(visited)) != len(visited) or path[-1] not in visited
            or steps < len(visited) - 1 or (steps - (len(path) - 1)) % 2):
        return None
    parents = raw.get("parents")
    if (not isinstance(parents, list) or len(parents) != len(visited) or parents[0] is not None
            or not all(type(parent) is int and 0 <= parent < i and _adjacent(visited[i], visited[parent])
                       for i, parent in enumerate(parents[1:], 1))):
        return None
    radius = raw.get("radius")
    if type(radius) is not int or not SEARCH_RING <= radius <= MAX_RADIUS or radius % SEARCH_RING:
        return None
    deferred = raw.get("deferred")
    if not isinstance(deferred, list) or len(deferred) > len(visited):
        return None
    frontier = {}
    for entry in deferred:
        if not isinstance(entry, dict):
            return None
        at, requested = entry.get("at"), entry.get("radius")
        if (type(at) is not int or not 0 <= at < len(visited) or at in frontier or type(requested) is not int
                or not SEARCH_RING < requested <= MAX_RADIUS or requested % SEARCH_RING):
            return None
        frontier[at] = requested
    destination = raw.get("destination")
    if destination is not None and (type(destination) is not int or frontier.get(destination, math.inf) > radius):
        return None
    if _ancestry(visited, parents, visited.index(path[-1])) != path:
        return None
    return CorridorLedger(path, visited, list(parents), steps, radius)


def _ancestry(visited: list[tuple], parents: list[int | None], index: int) -> list[tuple]:
    ancestors = []
    while index is not None:
        ancestors.append(visited[index])
        index = parents[index]
    return list(reversed(ancestors))


def _proven_views(previous: dict, search: dict, points: list[tuple], visited: list[tuple]) -> bool:
    earlier = previous.get("portal_sightings", [])
    sightings = search.get("portal_sightings", [])
    if (not isinstance(earlier, list) or not isinstance(sightings, list)
            or len(earlier) > len(sightings) or len(sightings) > 12 or sightings[:len(earlier)] != earlier):
        return False
    frame_cells = set()
    for i, view in enumerate(sightings):
        if not isinstance(view, dict):
            return False
        frame, stand = _waypoint(view.get("frame")), _waypoint(view.get("stand"))
        if (frame is None or type(frame[1]) is not int or frame in frame_cells or stand not in visited
                or i >= len(earlier) and stand not in points or math.dist(frame, stand) > 12.5):
            return False
        frame_cells.add(frame)
    if search.get("phase") != "frames_found":
        return True
    scan = search.get("scan")
    if not isinstance(scan, dict) or scan.get("source") != "corridor_views" or scan.get("line_of_sight") is not True:
        return False
    coordinates = scan.get("frames")
    if not isinstance(coordinates, list) or len(coordinates) != 12 or set(map(_waypoint, coordinates)) != frame_cells:
        return False
    x0 = min(frame[0] for frame in frame_cells)
    z0 = min(frame[2] for frame in frame_cells)
    y = next(iter(frame_cells))[1]
    ring = {(x0+x, y, z0+z) for x in range(5) for z in range(5) if (x in (0, 4)) != (z in (0, 4))}
    return frame_cells == ring


def verify_corridor_search(previous: object, search: object, position: object) -> bool:
    if not isinstance(previous, dict) or not isinstance(search, dict):
        return False
    if (not previous.get("search_id") or previous.get("phase") not in {"descend", "blocked"}
            or any(previous.get(key) != search.get(key) for key in ("search_id", "evidence", "eye_accounting", "estimate"))):
        return False
    result = _ledger(search.get("corridor"))
    if result is None:
        return False
    path, visited, steps = result.path, result.visited, result.steps
    if not _landed_at(position, path[-1]) or not _landed_at(search.get("position"), path[-1]):
        return False
    descent = previous.get("descent")
    after = search.get("descent")
    if not isinstance(descent, dict) or not isinstance(after, dict):
        return False
    before_layers, after_layers = descent.get("layers_completed"), after.get("layers_completed")
    if (type(before_layers) is not int or type(after_layers) is not int
            or any(descent.get(key) != after.get(key) for key in ("max_layers", "segment_layers", "shaft_detours"))):
        return False

    if "corridor" in previous:
        previous_state = _ledger(previous["corridor"])
        if previous_state is None or before_layers != after_layers or result.radius < previous_state.radius:
            return False
    else:
        origin = path[0]
        start = _coordinates(previous.get("position"))
        if (start is None or type(descent.get("segment_layers")) is not int
                or not 0 <= after_layers - before_layers <= descent["segment_layers"] + 1
                or math.floor(start[0]) != origin[0] or math.floor(start[2]) != origin[2]
                or math.floor(start[1]) - math.floor(origin[1]) != after_layers - before_layers):
            return False
        previous_state = CorridorLedger([origin], [origin], [None], 0, SEARCH_RING)

    trail = search.get("corridor_trail")
    if not isinstance(trail, list) or not 1 <= len(trail) <= CORRIDOR_SEGMENT_STEPS + 1:
        return False
    points = [_waypoint(point) for point in trail]
    if (None in points or points[0] != previous_state.path[-1] or points[-1] != path[-1]
            or steps - previous_state.steps != len(points) - 1):
        return False
    previous_visited, parents = previous_state.visited, previous_state.parents
    indices = {point: i for i, point in enumerate(previous_visited)}
    at = indices[points[0]]
    for point in points[1:]:
        if not _adjacent(previous_visited[at], point):
            return False
        next_index = indices.get(point)
        if next_index is None:
            next_index = len(previous_visited)
            previous_visited.append(point)
            indices[point] = next_index
            parents.append(at)
        elif parents[next_index] != at and parents[at] != next_index:
            return False
        at = next_index
    return previous_visited == visited and parents == result.parents and _proven_views(previous, search, points, visited)
