#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WALL-E Control System - Lidar Room Tracking

Works out where WALL-E is in the room from the lidar itself, so what the Lidar
screen remembers can stay put while he drives. Heading comes from the L2's IMU;
position comes from lining each new scan up with the last few.

The room frame starts at WALL-E's position when tracking starts: metres, z up,
yaw in radians, left positive. Robot frame points are x right, y forward.
"""

import math
from collections import deque
from typing import Optional

import numpy as np

try:
    from scipy.spatial import cKDTree as _KDTree
except Exception:
    _KDTree = None

MAP_SCANS = 15
MAP_POINTS_PER_SCAN = 1200
MAP_CELL_M = 0.08
MATCH_POINTS = 450
MATCH_ITERATIONS = 6
MATCH_NEIGHBOURS = 8
MATCH_RADIUS_M = 0.5
# Height counts for less than position when looking for neighbours, since walls are upright
MATCH_HEIGHT_SCALE = np.array([1.0, 1.0, 0.4])
MATCH_MIN_Z_M = 0.1
MATCH_MAX_Z_M = 2.2
# Fewest points that must agree on the surfaces around them for a scan to count
MATCH_MIN_INLIERS = 40
MATCH_MIN_RATIO = 0.35
# Share of the matched surface that must face along his path; a bare corridor
# has none, so nothing there shows how far he has moved
MATCH_MIN_FACING = 0.04
# Tracks can't slide sideways, so sideways movement is held back hard and
# changes of speed only gently
SIDEWAYS_WEIGHT = 60.0
FORWARD_WEIGHT = 2.0
MAX_SPEED_MPS = 1.5
MAX_YAW_STEP_RAD = math.radians(60.0)
MAX_GAP_S = 1.0
LOST_AFTER = 3
PERSON_RADIUS_M = 0.5


def wrap_angle(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


def to_room(points: np.ndarray, pose) -> np.ndarray:
    """Robot frame points (N, 2 or 3) seen from pose (x, y, yaw), in the room frame."""
    c, s = math.cos(pose[2]), math.sin(pose[2])
    out = np.array(points, dtype=np.float64)
    out[:, 0] = pose[0] + c * points[:, 0] - s * points[:, 1]
    out[:, 1] = pose[1] + s * points[:, 0] + c * points[:, 1]
    return out


def to_robot(points: np.ndarray, pose) -> np.ndarray:
    """Room frame points (N, 2 or 3) as seen from pose (x, y, yaw)."""
    c, s = math.cos(pose[2]), math.sin(pose[2])
    out = np.array(points, dtype=np.float64)
    dx, dy = points[:, 0] - pose[0], points[:, 1] - pose[1]
    out[:, 0] = c * dx + s * dy
    out[:, 1] = -s * dx + c * dy
    return out


def _even_out(points: np.ndarray, cell: float) -> np.ndarray:
    """One averaged point per cell, so surfaces seen many times don't bunch up."""
    idx = np.floor(points / cell).astype(np.int64)
    codes = (idx[:, 0] << 40) + (idx[:, 1] << 20) + idx[:, 2]
    _, owner, counts = np.unique(codes, return_inverse=True, return_counts=True)
    owner = owner.reshape(-1)
    return np.stack([np.bincount(owner, weights=points[:, i]) / counts for i in range(3)], axis=1)


class RoomTracker:
    """WALL-E's pose in the room, updated once per lidar scan."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.pose = np.zeros(3)
        self.speed = 0.0
        self.restarted = False
        self._scans: deque = deque(maxlen=MAP_SCANS)
        self._last_yaw: Optional[float] = None
        self._last_time: Optional[float] = None
        self._misses = 0

    @property
    def locked(self) -> bool:
        """True while the position can be trusted."""
        return _KDTree is not None and self._last_yaw is not None and self._misses < LOST_AFTER

    def update(self, points: np.ndarray, yaw: Optional[float], still: bool, now: float, people=()) -> np.ndarray:
        """Pose for a new scan. still means the backend knows the tracks are stopped, which holds the
        position exactly. people are robot frame centres to leave out of the matching.
        restarted is set when the scan can't be linked to the earlier ones (a long gap or a heading
        jump), in which case anything remembered in the room frame is out of date."""
        gap = None if self._last_time is None else now - self._last_time
        turn = 0.0 if yaw is None or self._last_yaw is None else wrap_angle(yaw - self._last_yaw)
        self.restarted = gap is not None and (gap > MAX_GAP_S or abs(turn) > MAX_YAW_STEP_RAD)
        if self.restarted:
            self._scans.clear()
            self.speed = 0.0
            self._misses = 0
            turn = 0.0
        self._last_time = now
        self._last_yaw = yaw
        heading = wrap_angle(self.pose[2] + turn)
        pts = self._matchable(points, people)

        if still or yaw is None or _KDTree is None or not self._scans:
            self.speed = 0.0
            self._misses = 0
            self.pose = np.array([self.pose[0], self.pose[1], heading])
        else:
            self._match(pts, heading, min(0.3, max(0.02, gap or 0.1)))
        if len(pts):
            step = max(1, len(pts) // MAP_POINTS_PER_SCAN)
            self._scans.append(to_room(pts[::step], self.pose))
        return self.pose

    @staticmethod
    def _matchable(points: np.ndarray, people) -> np.ndarray:
        """Points on walls and furniture: inside the height band and away from tracked people."""
        keep = (points[:, 2] > MATCH_MIN_Z_M) & (points[:, 2] < MATCH_MAX_Z_M)
        for x, y in people:
            keep &= (points[:, 0] - x) ** 2 + (points[:, 1] - y) ** 2 > PERSON_RADIUS_M ** 2
        return points[keep]

    def _match(self, pts: np.ndarray, heading: float, dt: float):
        """Slide the scan along WALL-E's heading until its points sit on the surfaces already seen."""
        ahead = np.array([-math.sin(heading), math.cos(heading)])
        side = np.array([math.cos(heading), math.sin(heading)])
        start = self.pose[:2]
        guess = start + ahead * self.speed * dt
        predicted = guess
        matched = False
        if len(pts) >= MATCH_MIN_INLIERS:
            sample = pts[::max(1, len(pts) // MATCH_POINTS)]
            known = _even_out(np.concatenate(self._scans), MAP_CELL_M)
            tree = _KDTree(known * MATCH_HEIGHT_SCALE)
            prior = FORWARD_WEIGHT * np.outer(ahead, ahead) + SIDEWAYS_WEIGHT * np.outer(side, side)
            for i in range(MATCH_ITERATIONS):
                placed = to_room(sample, (guess[0], guess[1], heading))
                dist, idx = tree.query(placed * MATCH_HEIGHT_SCALE, k=MATCH_NEIGHBOURS, distance_upper_bound=MATCH_RADIUS_M)
                near = np.isfinite(dist[:, -1])
                if near.sum() < MATCH_MIN_INLIERS:
                    matched = False
                    break
                patch = known[idx[near], :2]
                middle = patch.mean(axis=1)
                spread = patch - middle[:, None]
                size, axes = np.linalg.eigh(np.einsum("nki,nkj->nij", spread, spread))
                normal = axes[:, :, 0]
                off = ((middle - placed[near, :2]) * normal).sum(axis=1)
                wall = size[:, 0] < 0.08 * size[:, 1]
                good = wall & (np.abs(off) < max(0.05, 0.3 / (i + 1)))
                matched = good.sum() >= MATCH_MIN_INLIERS and good.sum() >= MATCH_MIN_RATIO * max(1, wall.sum())
                n = normal[good]
                matched = matched and ((n @ ahead) ** 2).mean() >= MATCH_MIN_FACING
                if not matched:
                    break
                step = np.linalg.solve(n.T @ n + prior, n.T @ off[good] + prior @ (predicted - guess))
                guess = guess + step
                if np.linalg.norm(step) < 0.002:
                    break

        limit = MAX_SPEED_MPS * dt
        moved = guess - start
        if matched and np.linalg.norm(moved) <= limit:
            self._misses = 0
            self.speed += 0.5 * (float(moved @ ahead) / dt - self.speed)
        else:
            self._misses += 1
            guess = predicted
            self.speed *= 0.8
        self.pose = np.array([guess[0], guess[1], heading])
