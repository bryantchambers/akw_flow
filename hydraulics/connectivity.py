"""Four-neighbour static spill diagnostics; these do not predict discharge.

The raster solver exchanges water across faces, so diagonal contact alone is
not a connection. A minimum bottleneck path minimizes the largest cell value
encountered. Applied to bed elevations this is a static spill elevation;
applied to bed minus an assumed water surface it is a stage-deficit diagnostic.
Neither establishes a sustained hydraulic gradient or a historical channel.
"""
import heapq
import numpy as np
from numba import njit


def _indices(seeds, size):
    raw = np.asarray(seeds)
    if raw.ndim != 1 or not raw.size or raw.dtype.kind not in 'iu' or np.any(raw < 0) or np.any(raw >= size):
        raise ValueError('Nonempty one-dimensional integer source indices required')
    return raw.astype(np.int64)


@njit(cache=True)
def _flood(values, allowed, seeds, cols):
    size = values.size
    distance = np.full(size, np.inf)
    heap = [(np.inf, -1)]
    heap.pop()
    for index in seeds:
        if allowed[index] and np.isfinite(values[index]):
            distance[index] = values[index]
            heapq.heappush(heap, (values[index], index))
    while heap:
        level, index = heapq.heappop(heap)
        if level > distance[index]:
            continue
        row, col = index // cols, index % cols
        for direction in range(4):
            neighbour = index + (-cols if direction == 0 else cols if direction == 1 else -1 if direction == 2 else 1)
            if neighbour < 0 or neighbour >= size or (direction == 2 and col == 0) or (direction == 3 and col == cols - 1):
                continue
            if not allowed[neighbour] or not np.isfinite(values[neighbour]):
                continue
            candidate = max(level, values[neighbour])
            if candidate < distance[neighbour]:
                distance[neighbour] = candidate
                heapq.heappush(heap, (candidate, neighbour))
    return distance


def spill_levels(values, seeds, allowed=None):
    values = np.asarray(values, dtype=float)
    if values.ndim != 2 or not values.size:
        raise ValueError('Nonempty 2D raster and valid source indices required')
    seeds = _indices(seeds, values.size)
    allowed = np.ones(values.shape, bool) if allowed is None else np.asarray(allowed, bool)
    if allowed.shape != values.shape:
        raise ValueError('Mask must match raster')
    return _flood(values.ravel(), allowed.ravel(), seeds, values.shape[1]).reshape(values.shape)


@njit(cache=True)
def _shortest(mask, seeds, targets, cols):
    queue = np.empty(mask.size, np.int64)
    previous = np.full(mask.size, -1, np.int64)
    head, tail, end = 0, 0, -1
    for index in seeds:
        if mask[index] and previous[index] == -1:
            previous[index] = index
            queue[tail] = index
            tail += 1
    while head < tail:
        index = queue[head]
        head += 1
        if targets[index]:
            end = index
            break
        col = index % cols
        for direction in range(4):
            neighbour = index + (-cols if direction == 0 else cols if direction == 1 else -1 if direction == 2 else 1)
            if neighbour < 0 or neighbour >= mask.size or (direction == 2 and col == 0) or (direction == 3 and col == cols - 1):
                continue
            if mask[neighbour] and previous[neighbour] == -1:
                previous[neighbour] = index
                queue[tail] = neighbour
                tail += 1
    path = []
    if end >= 0:
        path.append(end)
        while previous[end] != end:
            end = previous[end]
            path.append(end)
    return np.asarray(path, dtype=np.int64)[::-1]


def shortest_face_path(mask, seeds, targets):
    mask = np.asarray(mask, bool)
    targets = np.asarray(targets, bool)
    if mask.ndim != 2 or not mask.size or targets.shape != mask.shape:
        raise ValueError('Matching masks and valid seeds required')
    seeds = _indices(seeds, mask.size)
    return _shortest(mask.ravel(), seeds, targets.ravel(), mask.shape[1])


def face_depths(terrain, depth):
    """Return the solver's east/south hydraulic face depths, before dry cutoff.

    A positive face depth alone supplies no direction, discharge or donor water
    guarantee. A wet cell next to a higher dry bed may have an inactive face.
    No-data faces are NaN; shapes are (rows, cols-1) and (rows-1, cols).
    """
    z = np.asarray(terrain, float)
    h = np.asarray(depth, float)
    if z.ndim != 2 or not z.size or h.shape != z.shape or not np.isfinite(h).all() or np.any(h < 0):
        raise ValueError('Matching nonempty terrain and finite nonnegative depth required')
    eta = z + h
    east = np.maximum(eta[:, :-1], eta[:, 1:]) - np.maximum(z[:, :-1], z[:, 1:])
    south = np.maximum(eta[:-1], eta[1:]) - np.maximum(z[:-1], z[1:])
    return east, south


@njit(cache=True)
def _face_search(east, south, west, north, seeds, targets, cols, stop):
    size = east.size
    previous = np.full(size, -1, np.int64)
    queue = np.empty(size, np.int64)
    head, tail, end = 0, 0, -1
    for index in seeds:
        if previous[index] < 0:
            previous[index] = index
            queue[tail] = index
            tail += 1
    while head < tail:
        index = queue[head]
        head += 1
        if stop and targets[index]:
            end = index
            break
        col = index % cols
        for direction in range(4):
            neighbour = index + (-cols if direction == 0 else cols if direction == 1 else -1 if direction == 2 else 1)
            if neighbour < 0 or neighbour >= size or (direction == 2 and col == 0) or (direction == 3 and col == cols - 1):
                continue
            active = north[neighbour] if direction == 0 else south[index] if direction == 1 else west[neighbour] if direction == 2 else east[index]
            if active and previous[neighbour] < 0:
                previous[neighbour] = index
                queue[tail] = neighbour
                tail += 1
    return previous, end


def _face_inputs(east, south, seeds, west, north):
    east, south = np.asarray(east, bool), np.asarray(south, bool)
    if east.ndim != 2 or south.ndim != 2 or east.shape[0] < 1 or south.shape != (east.shape[0] - 1, east.shape[1] + 1):
        raise ValueError('East and south masks must have adjacent raster-face shapes')
    shape = (east.shape[0], east.shape[1] + 1)
    west = east if west is None else np.asarray(west, bool)
    north = south if north is None else np.asarray(north, bool)
    if west.shape != east.shape or north.shape != south.shape:
        raise ValueError('Reverse masks must match their corresponding face shapes')
    def pad(a, horizontal):
        out = np.zeros(shape, bool)
        if horizontal: out[:, :-1] = a
        else: out[:-1] = a
        return out.ravel()
    return shape, _indices(seeds, np.prod(shape)), [pad(a, horizontal) for a, horizontal in [(east, True), (south, False), (west, True), (north, False)]]


def face_reachable(east, south, seeds, *, west=None, north=None):
    """Cells reached through explicitly supplied faces (bidirectional by default).

    For a directed graph, east/south are positive-direction masks and west/north
    are reverse-direction masks. This supports measured flux masks without
    mistaking downhill water-surface gradients for saved momentum fluxes.
    """
    shape, seeds, edges = _face_inputs(east, south, seeds, west, north)
    previous, _ = _face_search(*edges, seeds, np.zeros(np.prod(shape), bool), shape[1], False)
    return (previous >= 0).reshape(shape)


def shortest_edge_path(east, south, seeds, targets, *, west=None, north=None):
    """Return a minimum-face-count path through supplied directed/undirected faces."""
    shape, seeds, edges = _face_inputs(east, south, seeds, west, north)
    targets = np.asarray(targets, bool)
    if targets.shape != shape:
        raise ValueError('Targets must match the raster shape')
    previous, end = _face_search(*edges, seeds, targets.ravel(), shape[1], True)
    path = []
    if end >= 0:
        path.append(end)
        while previous[end] != end:
            end = previous[end]
            path.append(end)
    return np.asarray(path[::-1], dtype=np.int64)
