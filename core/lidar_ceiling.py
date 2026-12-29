#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WALL-E Control System - Lidar Ceiling Detection

Works out whether there is a ceiling overhead and how high it is, so the Lidar
screen can leave it out and still show everything below it, or everything there
is when WALL-E is outside.

Looking down on the room as a grid, a ceiling is a solid patch of cells whose
highest returns are level with their neighbours, or step gently for a sloping
roof. Leaves and branches are ragged, and walls and poles are only a cell or two
thick, so neither counts.
"""

import math
from collections import deque

import numpy as np

# Height limit until the first decision
UNKNOWN_LIMIT_M = 2.2
# Height limit when there is no ceiling
OPEN_LIMIT_M = 15.0
# How far below the ceiling dots stop, to leave out lights and small mount errors
BELOW_CEILING_M = 0.2
MIN_CEILING_M = 1.9
SEARCH_RADIUS_M = 8.0
CELL_M = 0.3
# Most that the highest return may differ between neighbouring cells of a ceiling
STEP_M = 0.22
# Dots stop at the low side of a sloping roof: this percentile of its heights
LOW_SIDE_PERCENTILE = 10
# Share of the overhead cells that must be smooth, and how many of them.
# The second pair applies while a ceiling is already known, so it isn't dropped too easily
FIND_SHARE, FIND_CELLS = 0.5, 15
KEEP_SHARE, KEEP_CELLS = 0.35, 10
SCANS = 15
MIN_SCAN_POINTS = 100
MIN_HIGH_POINTS = 150
CHECK_INTERVAL_S = 0.5
# Checks in a row that must agree before the height changes
AGREE_CHECKS = 3
AGREE_M = 0.25
HEIGHT_EASE = 0.3


class CeilingFinder:
    """Ceiling height averaged over the last few seconds of scans."""

    def __init__(self):
        self.reset()

    def reset(self):
        self._scans: deque = deque(maxlen=SCANS)
        self._last_check = -math.inf
        self._candidate = None
        self._agreed = 0
        # None until decided, then the ceiling height, or infinity in the open
        self.height = None

    @property
    def limit(self) -> float:
        """Height above which dots are left out."""
        if self.height is None:
            return UNKNOWN_LIMIT_M
        return min(OPEN_LIMIT_M, self.height - BELOW_CEILING_M)

    def update(self, points: np.ndarray, now: float) -> float:
        """Add one scan (robot frame, metres) and return the height limit."""
        if len(points) < MIN_SCAN_POINTS:
            return self.limit
        high = points[(points[:, 2] > MIN_CEILING_M) & (np.hypot(points[:, 0], points[:, 1]) < SEARCH_RADIUS_M)]
        self._scans.append(np.asarray(high, dtype=np.float32))
        if len(self._scans) == SCANS and now - self._last_check >= CHECK_INTERVAL_S:
            self._last_check = now
            self._consider(self._measure(np.concatenate(self._scans)))
        return self.limit

    def _consider(self, found: float):
        """Take a new height once several checks in a row agree on it."""
        if self._candidate is not None and self._same(found, self._candidate):
            self._agreed += 1
        else:
            self._agreed = 1
        self._candidate = found
        if self.height is not None and math.isfinite(found) and self._same(found, self.height):
            self.height += (found - self.height) * HEIGHT_EASE
        elif self._agreed >= AGREE_CHECKS:
            self.height = found

    @staticmethod
    def _same(a: float, b: float) -> bool:
        return a == b or abs(a - b) < AGREE_M

    def _measure(self, high: np.ndarray) -> float:
        """Ceiling height seen in these overhead points, or infinity if there isn't one."""
        if len(high) < MIN_HIGH_POINTS:
            return math.inf
        side = int(2 * SEARCH_RADIUS_M / CELL_M) + 3
        ix, iy = (np.floor((high[:, :2] + SEARCH_RADIUS_M) / CELL_M).astype(int) + 1).T
        tops = np.zeros((side, side))
        np.maximum.at(tops, (ix, iy), high[:, 2])

        cell = tops[1:-1, 1:-1]
        level = np.zeros(cell.shape, dtype=int)
        for other in (tops[2:, 1:-1], tops[:-2, 1:-1], tops[1:-1, 2:], tops[1:-1, :-2]):
            level += (other > 0) & (np.abs(other - cell) < STEP_M)
        smooth = cell[(cell > 0) & (level >= 3)]

        known = self.height is not None and math.isfinite(self.height)
        share_needed, cells_needed = (KEEP_SHARE, KEEP_CELLS) if known else (FIND_SHARE, FIND_CELLS)
        if len(smooth) < max(cells_needed, share_needed * np.count_nonzero(tops)):
            return math.inf
        return float(np.percentile(smooth, LOW_SIDE_PERCENTILE))
