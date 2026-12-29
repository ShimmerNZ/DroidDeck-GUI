#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WALL-E Control System - Lidar Mover Detection

Finds people by what has changed. Everything that stays put for a couple of
seconds is learnt as background in room coordinates, so it holds while WALL-E
drives. Points that aren't background, and sit in front of background that used
to be visible there, belong to something that has moved in. Clusters of those
that are the size of a person are reported, however close they are to walls and
furniture.
"""

import math
from collections import deque
from typing import Dict, List, Optional

import numpy as np

from core.lidar_frames import _components, _split_heads
from core.lidar_motion import to_robot, to_room

VOXEL_M = 0.12
MIN_Z_M = 0.12
# A place counts as background once it has been seen this often, over this long
LEARN_SCANS = 4
LEARN_S = 2.0
FORGET_S = 90.0
# Background is dropped sooner when nothing has been seen there this long and the lidar now sees past it
GONE_S = 3.0
RECENT_SCANS = 10
REFRESH_S = 0.5
# Neighbouring voxels that also count as background, to allow for noise and position error
NEIGHBOURS = [(x, y, 0) for x in (-1, 0, 1) for y in (-1, 0, 1)] + [(0, 0, 1), (0, 0, -1)]
# Directions seen from the sensor are split into bins this size to compare with the background
BIN_DEG = 4.0
BINS = (int(360 / BIN_DEG), int(180 / BIN_DEG))
FRONT_MARGIN_M = 0.3
# Movement needs this many recent scans of points to make out a shape
SCANS = 4
CELL_M = 0.15
MIN_CELL_POINTS = 2
MIN_POINTS = 14
MIN_WIDTH_M = 0.2
MAX_WIDTH_M = 1.2
MIN_TOP_M = 0.7
MAX_TOP_M = 2.3
MAX_FOOT_M = 0.9
MIN_SPAN_M = 0.45
MAX_RANGE_M = 9.0
# At least this far around a tracked person's middle isn't learnt as background, so they don't wear away
PERSON_RADIUS_M = 0.45
# A cluster is certain when this share of it is in front of known background, rather than of empty space
CERTAIN_SHARE = 0.5
# An uncertain cluster has to stand clear: the space this far around it holds few other points
CLEAR_M = 0.45
CLEAR_SHARE = 0.4


def _codes(cells: np.ndarray) -> np.ndarray:
    c = cells.astype(np.int64) + (1 << 19)
    return (c[:, 0] << 40) | (c[:, 1] << 20) | c[:, 2]


def _in_sorted(values: np.ndarray, table: np.ndarray) -> np.ndarray:
    if len(table) == 0:
        return np.zeros(len(values), dtype=bool)
    at = np.minimum(np.searchsorted(table, values), len(table) - 1)
    return table[at] == values


def _direction(points: np.ndarray, sensor: np.ndarray):
    """Direction bin and range from the sensor of robot frame points."""
    rel = points - sensor
    r = np.maximum(1e-6, np.linalg.norm(rel, axis=1))
    az = ((np.arctan2(rel[:, 0], rel[:, 1]) / (2 * math.pi) + 0.5) * BINS[0]).astype(int) % BINS[0]
    el = ((np.arcsin(np.clip(rel[:, 2] / r, -1, 1)) / math.pi + 0.5) * BINS[1]).astype(int)
    return az * BINS[1] + np.minimum(el, BINS[1] - 1), r


class MoverFinder:
    """Person-sized things that have moved in front of the learnt background."""

    def __init__(self):
        self.reset()

    def reset(self):
        self._cells = np.empty((0, 3), dtype=np.int64)
        self._code = np.empty(0, dtype=np.int64)
        self._first = np.empty(0)
        self._last = np.empty(0)
        self._seen = np.empty(0, dtype=np.int64)
        self._background = np.empty(0, dtype=np.int64)
        self._surface = np.empty((0, 3))
        self._refreshed = -math.inf
        self._moving: deque = deque(maxlen=SCANS)
        self._recent: deque = deque(maxlen=RECENT_SCANS)

    def update(self, points: np.ndarray, pose, sensor_pos, max_z: float, now: float,
               people=()) -> List[Dict]:
        """Add one scan (robot frame, metres) taken from pose and return the movers in the robot frame.
        people are the robot frame detections of tracked people, which aren't learnt."""
        keep = (points[:, 2] > MIN_Z_M) & (points[:, 2] < max_z)
        pts = np.asarray(points[keep], dtype=np.float64)
        room = to_room(pts, pose)
        sensor = np.asarray(sensor_pos, dtype=np.float64)
        self._recent.append(room)
        if now - self._refreshed >= REFRESH_S:
            self._refresh(now, pose, sensor)
        moving, certain = self._is_moving(pts, room, pose, sensor)
        self._learn(pts, room, now, people)
        self._moving.append(np.column_stack([room[moving], certain[moving]]))
        return [d for d in self._people(pose) if d["moving"] or self._stands_clear(d["box"], pts)]

    def _learn(self, pts: np.ndarray, room: np.ndarray, now: float, people):
        """Note which places have something in them, leaving out tracked people."""
        keep = np.ones(len(pts), dtype=bool)
        for person in people:
            x0, y0, x1, y1, _ = person["box"]
            keep &= (pts[:, 0] < x0) | (pts[:, 0] > x1) | (pts[:, 1] < y0) | (pts[:, 1] > y1)
            x, y = person["centre"]
            keep &= np.hypot(pts[:, 0] - x, pts[:, 1] - y) > PERSON_RADIUS_M
        cells = np.floor(room[keep] / VOXEL_M).astype(np.int64)
        if len(cells) == 0:
            return
        code, index = np.unique(_codes(cells), return_index=True)
        cells = cells[index]
        known = _in_sorted(code, self._code)
        at = np.searchsorted(self._code, code[known])
        self._last[at] = now
        self._seen[at] += 1
        new = ~known
        if new.any():
            merged = np.concatenate([self._code, code[new]])
            order = np.argsort(merged, kind="stable")
            count = int(new.sum())
            self._code = merged[order]
            self._cells = np.concatenate([self._cells, cells[new]])[order]
            self._first = np.concatenate([self._first, np.full(count, now)])[order]
            self._last = np.concatenate([self._last, np.full(count, now)])[order]
            self._seen = np.concatenate([self._seen, np.ones(count, dtype=np.int64)])[order]

    def _refresh(self, now: float, pose, sensor: np.ndarray):
        """Drop places that are now empty or not seen for a long time, and work out which of the rest
        are background. Places hidden behind someone are kept."""
        self._refreshed = now
        keep = now - self._last <= FORGET_S
        unseen = np.flatnonzero(now - self._last > GONE_S)
        if len(unseen):
            nearest = np.full(BINS[0] * BINS[1], np.inf)
            at, r = _direction(to_robot(np.concatenate(list(self._recent)), pose), sensor)
            np.minimum.at(nearest, at, r)
            nearest[np.isinf(nearest)] = 0.0
            at, r = _direction(to_robot((self._cells[unseen] + 0.5) * VOXEL_M, pose), sensor)
            keep[unseen[r < nearest[at] - FRONT_MARGIN_M]] = False
        if not keep.all():
            self._code, self._cells = self._code[keep], self._cells[keep]
            self._first, self._last, self._seen = self._first[keep], self._last[keep], self._seen[keep]
        cells = self._cells[(self._seen >= LEARN_SCANS) & (self._last - self._first >= LEARN_S)]
        self._surface = (cells + 0.5) * VOXEL_M
        self._background = (np.unique(np.concatenate([_codes(cells + np.array(n)) for n in NEIGHBOURS]))
                            if len(cells) else np.empty(0, dtype=np.int64))

    def _is_moving(self, pts: np.ndarray, room: np.ndarray, pose, sensor: np.ndarray):
        """Which points aren't background and have either background further away in the same direction,
        or nothing known there at all; and which of them have that background, so are certain."""
        if len(pts) == 0 or len(self._surface) == 0:
            return np.zeros(len(pts), dtype=bool), np.zeros(len(pts), dtype=bool)
        fresh = ~_in_sorted(_codes(np.floor(room / VOXEL_M)), self._background)
        behind = np.zeros(BINS[0] * BINS[1])
        at, r = _direction(to_robot(self._surface, pose), sensor)
        np.maximum.at(behind, at, r)
        at, r = _direction(pts, sensor)
        in_front = r < behind[at] - FRONT_MARGIN_M
        return fresh & (in_front | (behind[at] == 0)), fresh & in_front

    def _people(self, pose) -> List[Dict]:
        """Person-sized clusters of the points that moved in the last few scans."""
        room = np.concatenate(list(self._moving))
        if len(room) < MIN_POINTS:
            return []
        pts = np.column_stack([to_robot(room[:, :3], pose), room[:, 3]])
        pts = pts[np.hypot(pts[:, 0], pts[:, 1]) < MAX_RANGE_M]
        if len(pts) < MIN_POINTS:
            return []
        keys, inverse, counts = np.unique(np.floor(pts[:, :2] / CELL_M).astype(np.int64), axis=0,
                                          return_inverse=True, return_counts=True)
        solid = counts >= MIN_CELL_POINTS
        if not solid.any():
            return []
        renumber = np.cumsum(solid) - 1
        inside = solid[inverse.reshape(-1)]
        pts, inverse = pts[inside], renumber[inverse.reshape(-1)[inside]]
        keys = keys[solid]
        top = np.full(len(keys), -np.inf)
        np.maximum.at(top, inverse, pts[:, 2])
        middles = (keys + 0.5) * CELL_M

        group_of = _components(keys)
        found = []
        for g in np.unique(group_of):
            for cells in _split_heads(np.flatnonzero(group_of == g), middles, top):
                det = self._describe(pts[np.isin(inverse, cells)])
                if det is not None:
                    found.append(det)
        return found

    @staticmethod
    def _stands_clear(box, pts: np.ndarray) -> bool:
        """Whether this scan has little else close around the box. Part of a wall coming into view doesn't."""
        x0, y0, x1, y1, _ = box
        inside = (pts[:, 0] >= x0) & (pts[:, 0] <= x1) & (pts[:, 1] >= y0) & (pts[:, 1] <= y1)
        around = ((pts[:, 0] >= x0 - CLEAR_M) & (pts[:, 0] <= x1 + CLEAR_M)
                  & (pts[:, 1] >= y0 - CLEAR_M) & (pts[:, 1] <= y1 + CLEAR_M) & ~inside)
        return around.sum() <= CLEAR_SHARE * inside.sum()

    @staticmethod
    def _describe(p: np.ndarray) -> Optional[Dict]:
        """Detection for one cluster, or None if it isn't the size and shape of a person."""
        if len(p) < MIN_POINTS:
            return None
        certain = bool(p[:, 3].mean() >= CERTAIN_SHARE)
        x0, y0 = np.percentile(p[:, :2], 3, axis=0)
        x1, y1 = np.percentile(p[:, :2], 97, axis=0)
        low, high = float(p[:, 2].min()), float(np.percentile(p[:, 2], 98))
        width = max(x1 - x0, y1 - y0)
        if not (MIN_WIDTH_M <= width <= MAX_WIDTH_M and MIN_TOP_M <= high <= MAX_TOP_M):
            return None
        if low > MAX_FOOT_M or high - low < MIN_SPAN_M:
            return None
        cx, cy = np.median(p[:, :2], axis=0)
        return {"box": (float(x0) - 0.1, float(y0) - 0.1, float(x1) + 0.1, float(y1) + 0.1, high),
                "centre": (float(cx), float(cy)), "distance": math.hypot(cx, cy),
                "label": "UNKNOWN", "short": high < 1.2, "moving": certain}
