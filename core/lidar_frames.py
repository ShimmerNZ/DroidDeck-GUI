#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WALL-E Control System - Lidar Frame Decoding and Person Detection

Decodes the binary point frames streamed by the backend lidar receiver and
finds person-shaped clusters in them. Points are metres in the robot frame:
x right, y forward, z up, origin on the floor under the robot centre.
"""

import math
import struct
import zlib
from typing import Dict, List, Optional, Tuple

import numpy as np

FRAME_HEADER_V1 = struct.Struct("<4sIdIH2x")   # magic, seq, stamp, point count, flags
# magic, seq, stamp, point count, flags, reserved, body yaw (rad), head pan (deg), head tilt (-1..1)
FRAME_HEADER_V2 = struct.Struct("<4sIdIHHfff")
FRAME_MAGICS = {b"LDR1": FRAME_HEADER_V1, b"LDR2": FRAME_HEADER_V2}
FLAG_ZLIB = 1
FLAG_YAW = 2
FLAG_HEAD = 4
FLAG_PARKED = 8
FLAG_BRAKE = 16
FLAG_BRAKE_LIMITING = 32
FLAG_SPEED = 64
FLAG_BRAKE_HOLDING = 128
SPEED_SHIFT = 8         # bits 8-15 of the flags hold the forward speed in cm/s when FLAG_SPEED is set
BRAKE_GAP_CLEAR = 0xFFFF

CELL_M = 0.15
MIN_Z_M = 0.05
MAX_Z_M = 2.6
PERSON_MIN_HEIGHT_M = 0.7
PERSON_MAX_HEIGHT_M = 2.4
PERSON_MIN_WIDTH_M = 0.15
PERSON_MAX_WIDTH_M = 0.9
PERSON_MAX_FOOT_Z_M = 0.6
PERSON_MIN_POINTS = 6
CEILING_REACH_M = 0.12
# A head is a cell at least this much higher than the cells around it, which
# lets a group standing shoulder to shoulder be split into separate people
HEAD_PROMINENCE_M = 0.12
HEAD_RING_M = (0.3, 0.6)
HEAD_SEPARATION_M = 0.4
HEAD_CLAIM_M = 0.5
# Splitting needs dense returns, so only clusters this close are split
SPLIT_RANGE_M = 5.0
# Only a person's head reaches within HEAD_BAND_M of their top; a wall, box or
# partly hidden panel has a whole ridge of cells at its top height
HEAD_BAND_M = 0.2
HEAD_MAX_CELLS = 5
# Clusters shorter than this could be a child, but also a bin or table, so the
# screen only shows them as people once they move or the camera confirms them
SHORT_PERSON_M = 1.2

try:
    from scipy import ndimage as _ndimage
except Exception:
    _ndimage = None


def decode_frame(data: bytes) -> Optional[Tuple[int, float, np.ndarray, Dict]]:
    """(sequence, timestamp, points Nx3 in metres, extras) from one binary frame, or None if it isn't one.
    extras holds "yaw" (body heading, radians) and "head" ((pan degrees, tilt -1..1)) when the frame has them,
    "parked" (True while the backend knows WALL-E is standing still), and "brake_gap" while auto-braking
    is watching: metres left before it stops forward drive (0 = won't move forward), or None for a clear path,
    with "brake_limiting" True while it would hold forward drive below full speed and "brake_holding" True
    while it is holding back the driver's input. "speed" is the commanded forward speed in m/s."""
    header = FRAME_MAGICS.get(bytes(data[:4]))
    if header is None or len(data) < header.size:
        return None
    fields = header.unpack_from(data)
    seq, stamp, count, flags = fields[1], fields[2], fields[3], fields[4]
    extras: Dict = {}
    if header is FRAME_HEADER_V2:
        yaw, pan, tilt = fields[6], fields[7], fields[8]
        if flags & FLAG_YAW:
            extras["yaw"] = float(yaw)
        if flags & FLAG_HEAD:
            extras["head"] = (float(pan), float(tilt))
        extras["parked"] = bool(flags & FLAG_PARKED)
        if flags & FLAG_BRAKE:
            extras["brake_gap"] = None if fields[5] == BRAKE_GAP_CLEAR else fields[5] / 100.0
            extras["brake_limiting"] = bool(flags & FLAG_BRAKE_LIMITING)
            extras["brake_holding"] = bool(flags & FLAG_BRAKE_HOLDING)
        if flags & FLAG_SPEED:
            extras["speed"] = ((flags >> SPEED_SHIFT) & 0xFF) / 100.0
    payload = data[header.size:]
    if flags & FLAG_ZLIB:
        payload = zlib.decompress(payload)
    pts = np.frombuffer(payload, dtype="<i2", count=count * 3).reshape(-1, 3).astype(np.float32) / 1000.0
    return seq, stamp, pts, extras


def _components(keys: np.ndarray) -> np.ndarray:
    """Label 8-connected groups of occupied grid cells; returns a component id per cell."""
    if _ndimage is not None:
        origin = keys.min(axis=0)
        ix = keys - origin
        grid = np.zeros(ix.max(axis=0) + 1, dtype=bool)
        grid[ix[:, 0], ix[:, 1]] = True
        labels, _ = _ndimage.label(grid, structure=np.ones((3, 3), dtype=bool))
        return labels[ix[:, 0], ix[:, 1]] - 1

    index = {(int(k[0]), int(k[1])): i for i, k in enumerate(keys)}
    comp = np.full(len(keys), -1, dtype=np.int64)
    next_id = 0
    for start in range(len(keys)):
        if comp[start] >= 0:
            continue
        comp[start] = next_id
        stack = [start]
        while stack:
            i = stack.pop()
            kx, ky = int(keys[i][0]), int(keys[i][1])
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    j = index.get((kx + dx, ky + dy))
                    if j is not None and comp[j] < 0:
                        comp[j] = next_id
                        stack.append(j)
        next_id += 1
    return comp


def _split_heads(cells: np.ndarray, centres: np.ndarray, zmax: np.ndarray) -> List[np.ndarray]:
    """Split one cluster into a group per head when it holds two or more people."""
    if len(cells) < 4 or zmax[cells].max() > PERSON_MAX_HEIGHT_M:
        return [cells]
    if np.linalg.norm(centres[cells].mean(axis=0)) > SPLIT_RANGE_M:
        return [cells]
    order = cells[np.argsort(-zmax[cells])]
    heads = []
    for c in order:
        z = zmax[c]
        if z < PERSON_MIN_HEIGHT_M:
            break
        if z > PERSON_MAX_HEIGHT_M:
            continue
        d = np.linalg.norm(centres[cells] - centres[c], axis=1)
        if (zmax[cells[d < HEAD_SEPARATION_M]] > z).any():
            continue
        ring = cells[(d >= HEAD_RING_M[0]) & (d <= HEAD_RING_M[1])]
        if len(ring) and z - zmax[ring].mean() < HEAD_PROMINENCE_M:
            continue
        if any(np.linalg.norm(centres[c] - centres[h]) < HEAD_SEPARATION_M for h in heads):
            continue
        heads.append(c)
    if len(heads) < 2:
        return [cells]
    d = np.linalg.norm(centres[cells][:, None, :] - centres[np.array(heads)][None, :, :], axis=2)
    owner = d.argmin(axis=1)
    near = d.min(axis=1) <= HEAD_CLAIM_M
    return [cells[(owner == k) & near] for k in range(len(heads))]


def camera_label(centre, bearings_deg: Optional[List[float]], match_deg: float = 12.0,
                 origin: Tuple[float, float] = (0.0, 0.0)) -> str:
    """PERSON when a camera person lies within match_deg of this direction from origin, otherwise UNKNOWN."""
    if bearings_deg:
        bearing = math.degrees(math.atan2(centre[0] - origin[0], centre[1] - origin[1]))
        if min(abs(bearing - b) for b in bearings_deg) <= match_deg:
            return "PERSON"
    return "UNKNOWN"


def detect_people(points: np.ndarray, bearings_deg: Optional[List[float]] = None,
                  match_deg: float = 12.0, origin: Tuple[float, float] = (0.0, 0.0),
                  max_z: float = MAX_Z_M) -> List[Dict]:
    """Person-shaped clusters: narrow, 0.7-2.4 m tall columns that reach the floor.

    A cluster with two or more distinct heads is split into one detection per
    head. Clusters under SHORT_PERSON_M are marked "short" so the caller can
    hold them back until they move. Clusters are labelled PERSON when a camera person lies within
    match_deg of their bearing as seen from origin (the camera's position), otherwise UNKNOWN. A person standing against a
    wall merges with it and is not reported. Points above max_z, the ceiling, are left out, and
    whatever reaches it is taken for a wall or cupboard.
    """
    if points is None or len(points) == 0:
        return []
    pts = points[(points[:, 2] > MIN_Z_M) & (points[:, 2] < min(MAX_Z_M, max_z))]
    tallest = min(PERSON_MAX_HEIGHT_M, max_z - CEILING_REACH_M)
    if len(pts) == 0:
        return []

    cells = np.floor(pts[:, :2] / CELL_M).astype(np.int64)
    keys, inverse, counts = np.unique(cells, axis=0, return_inverse=True, return_counts=True)
    inverse = inverse.reshape(-1)
    zmax = np.full(len(keys), -np.inf)
    zmin = np.full(len(keys), np.inf)
    np.maximum.at(zmax, inverse, pts[:, 2])
    np.minimum.at(zmin, inverse, pts[:, 2])
    sums = np.zeros((len(keys), 2))
    np.add.at(sums, inverse, pts[:, :2])
    centres = (keys + 0.5) * CELL_M

    comp_of = _components(keys)
    order = np.argsort(comp_of, kind="stable")
    bounds = np.flatnonzero(np.diff(comp_of[order])) + 1
    detections = []
    for group in np.split(order, bounds):
        for comp in _split_heads(group, centres, zmax):
            if len(comp) == 0:
                continue
            cx0, cy0 = keys[comp, 0].min() * CELL_M, keys[comp, 1].min() * CELL_M
            cx1, cy1 = (keys[comp, 0].max() + 1) * CELL_M, (keys[comp, 1].max() + 1) * CELL_M
            width = max(cx1 - cx0, cy1 - cy0)
            top = float(zmax[comp].max())
            if not (PERSON_MIN_WIDTH_M <= width <= PERSON_MAX_WIDTH_M):
                continue
            if not (PERSON_MIN_HEIGHT_M <= top <= tallest):
                continue
            n = counts[comp].sum()
            if zmin[comp].min() > PERSON_MAX_FOOT_Z_M or n < PERSON_MIN_POINTS:
                continue
            if top >= SHORT_PERSON_M and np.count_nonzero(zmax[comp] >= top - HEAD_BAND_M) > HEAD_MAX_CELLS:
                continue

            cx, cy = sums[comp].sum(axis=0) / n
            label = camera_label((cx, cy), bearings_deg, match_deg, origin)
            detections.append({
                "box": (cx0, cy0, cx1, cy1, top),
                "centre": (float(cx), float(cy)),
                "distance": math.hypot(cx, cy),
                "label": label,
                "short": top < SHORT_PERSON_M,
            })
    return detections
