#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WALL-E Control System - 3D Lidar Surroundings Screen

Shows the point cloud from the forward-facing Unitree L2 as a 3D scene with
WALL-E in the middle. Static returns above the floor are drawn as dots that grow with distance and are coloured
by height, and tracked people as walking figures with trails and labels. The dots are remembered in room
coordinates, so walls stay put while WALL-E drives and turns through them.
"""

import math
import os
import time
from collections import deque
from typing import Dict, List, Optional

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
                         QMatrix4x4, QPolygonF, QRadialGradient, QVector2D, QVector3D, QVector4D)
from PyQt6.QtOpenGL import (QOpenGLBuffer, QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat, QOpenGLShader,
                            QOpenGLShaderProgram, QOpenGLVersionFunctionsFactory, QOpenGLVersionProfile,
                            QOpenGLVertexArrayObject)
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from core.logger import get_logger
from core.lidar_ceiling import CeilingFinder
from core.lidar_frames import FRAME_MAGICS, camera_label, decode_frame, detect_people
from core.lidar_motion import RoomTracker, to_robot, to_room, wrap_angle
from core.lidar_movers import MoverFinder
from core.theme_manager import theme_manager
from widgets.base_screen import BaseScreen
from widgets.camera_screen import CARD_OBJECT_NAME, button_style, card_style, px_font

CARD_WIDTH = 1061
CARD_HEIGHT = 516
CARD_PADDING = 6
HEADER_HEIGHT = 30
HEADER_INSET = 8

MODEL_PATH = "resources/models/robot.obj"
MODEL_UP_AXIS = "z"
MODEL_YAW_DEG = 180.0
MODEL_MAX_TRIANGLES = 3000
MODEL_MAX_TRIANGLES_GL = 200000
MODEL_DEFAULT_COLOUR = (0.78, 0.67, 0.43)
# The head is the part of the model above the neck post, turned about the post with the real head's pan
MODEL_HEAD_Z_M = 0.75
MODEL_NECK_XY = (0.0, -0.08)
USE_OPENGL = True

FRAME_INTERVAL_MS = 16
SCAN_INTERVAL_S = 0.1
SENSOR_POS = np.array([0.0, 0.5, 0.22])
DOME_HALF_ANGLE_DEG = 96.0
DEFAULT_DISTANCE = 9.6
DEFAULT_PITCH = 0.49
FIELD_OF_VIEW_DEG = 60.0
CAMERA_EASE = 0.08
VIEW_PRESETS = {
    "chase": {"target": (0.0, 3.2, 0.7), "pitch": 0.49, "distance": 9.6},
    "top": {"target": (0.0, 3.5, 0.0), "pitch": 1.3, "distance": 13.0},
    "eye": {"pitch": 0.12},
}
VIEW_ORDER = ("chase", "top", "eye")
HEAD_POS = np.array([0.0, 0.15, .82])
# Degrees the eye view tilts at full head tilt either way from home
HEAD_TILT_RANGE_DEG = 40.0
# Head positions arrive with the scans; the drawn head glides from one to the next over the time between them
HEAD_GLIDE_MIN_S = 0.05
HEAD_GLIDE_MAX_S = 0.25
CAMERA_HFOV_DEG = 66.0
ATTENTION_MATCH_DEG = 12.0
ATTENTION_TIMEOUT_S = 5.0
OBSTACLE_MAX_Z_M = 1.5
LIVE_TIMEOUT_S = 3.0
LIVE_DETECT_FRAMES = 3
NOTICE_SECONDS = 5.0
STATUS_POLL_S = 2.0
LEVEL_CONFIRM_MS = 4000

FLOOR_HEIGHT = 0.06
DOT_MIN_M = 0.02
DOT_PER_M = 0.02
DOT_MAX_M = 0.15
DOT_LEVEL_RATIO = 1.12
DOT_FILL = 0.8
DOT_FADE_FROM = 0.75
DOT_COARSE_RATIO = 1.6
DOT_MAX_PX = 48.0
DOT_MAX_PX_EYE = 16.0
DOT_HEIGHT_COLOURS = [(0.0, (230, 40, 30)), (0.35, (250, 130, 25)), (0.7, (245, 220, 40)),
                      (1.1, (90, 220, 60)), (1.6, (40, 200, 210)), (2.2, (50, 90, 240))]
# Dots are kept up to just below the ceiling, or to any height outside. Each view then hides what would cover
# WALL-E: (height shown up to a distance from him, that distance, how much higher per metre beyond it)
HEIGHT_LIMITS = {"chase": (2.2, 1.5, 1.0), "top": (2.2, 0.0, 0.0), "eye": (100.0, 0.0, 0.0)}
# Below this height only horizontal distance sets a dot's size, above it the height counts too
DOT_FLAT_Z_M = 2.2
VOXEL_LIFETIME_S = 1.5
PARKED_LIFETIME_S = 5.0
PARKED_SETTLE_S = 1.0
ROOM_LIFETIME_S = 6.0
CLEAR_AZ_BINS = 120
CLEAR_EL_BINS = 60
CLEAR_MARGIN_M = 0.4
CLEAR_MIN_AGE_S = 0.25
CLEAR_MIN_BINS = 5
# Dots dim with distance from WALL-E, down to FADE_DIM of full brightness at the far side of the room.
# The far side is where FADE_PERCENTILE of the dots are closer, eased over FADE_SETTLE_S so stray readings
# and doorways don't swing it. Fading starts FADE_START of the way there
FADE_DIM = 0.35
FADE_START = 0.2
FADE_PERCENTILE = 95
FADE_SETTLE_S = 3.0
FADE_FAR_MIN_M = 1.5
FADE_FAR_MAX_M = 10.0
# The top view is a map, so it keeps a fixed, slight fade: start and end distance, and brightness at the end
FADE_TOP = (2.5, 11.86, 0.64)
TRACK_MATCH_M = 0.8
TRACK_VISIBLE_S = 1.0
TRACK_KEEP_S = 2.5
TRACK_MATCH_GROWTH_M = 0.5
CENTRE_DEADBAND_M = 0.06
CENTRE_CREEP = 0.15
STILL_DISTANCE_M = 0.06
HEADING_MIN_MOVE_M = 0.1
MOVER_MIN_M = 0.5
# Something seen moving against the background needs less travel to be shown, but has to last this long
SEEN_MOVING_MIN_M = 0.25
SEEN_MOVING_MIN_S = 0.4
# A shape found without movement is dropped when a mover is this close, as they're the same person
SAME_PERSON_M = 0.7
# A figure that stays within IDLE_MOVE_M for this long goes back to being part of the room
IDLE_MOVE_M = 0.25
IDLE_SHORT_S = 5.0
IDLE_TALL_S = 30.0
SHORT_FIGURE_M = 1.2
CAMERA_PEOPLE_MAX_AGE_S = 0.5
DISPLAY_EASE = 12.0
TRAIL_SECONDS = 3.0
POP_SECONDS = 0.8
FIGURE_HEIGHT_M = 1.81
FIGURE_MIN_HEIGHT_M = 0.7
FIGURE_MAX_HEIGHT_M = 2.1
POSE_LEAD_S = 0.15
POSE_SNAP_M = 1.0
TIMING_LOG_INTERVAL_S = 3.0

PALETTES = {
    "cyan": {
        "ramp": [(40, 70, 90), (60, 140, 190), (95, 211, 255), (190, 235, 255), (255, 255, 255)],
        "block": (120, 200, 255), "person": (73, 209, 122), "unknown": (242, 178, 51),
        "accent": (140, 220, 255), "fog": (5, 9, 12), "bg": ("#081016", "#030507"),
        "grid": QColor(90, 160, 190, 23),
    },
    "amber": {
        "ramp": [(70, 45, 20), (150, 90, 30), (225, 160, 20), (245, 200, 90), (255, 230, 160)],
        "block": (225, 160, 20), "person": (110, 230, 200), "unknown": (255, 140, 60),
        "accent": (255, 190, 80), "fog": (12, 9, 5), "bg": ("#0d0a06", "#050403"),
        "grid": QColor(225, 160, 20, 20),
    },
}
PALETTE = PALETTES["cyan"]
LEVEL_CONFIRM_STYLE = """
        QPushButton, QPushButton:hover, QPushButton:pressed {
            background: #2a1c08;
            color: #f2b233;
            border: 1px solid #f2b233;
        }
"""
DANGER_COL = (232, 64, 42)
STRIP_COL = (204, 219, 224)
STRIP_ALPHA = 0.32
STRIP_ALERT_ALPHA = 0.6
STRIP_EASE = 6.0
STRIP_MIN_M = 0.03
GRID_HALF_M = 11
GRID_ALPHA = 0.16
VIGNETTE_ALPHA = 90
RING_RADII_M = (1.0, 2.0, 5.0, 10.0)
RING_COL = (140, 220, 255)
RING_ALPHA = 0.22
RING_LABEL_ALPHA = 0.6
RING_INSET_RAD = 0.15
RING_LABEL_ANGLE_RAD = 0.55
ZOOM_MIN_M = 3.5
ZOOM_MAX_M = 20.0
AUTO_FIT_FULL_M = 9.0
AUTO_FIT_MARGIN = 1.15
AUTO_FIT_MIN_M = 2.5
AUTO_FIT_PERCENTILE = 90
AUTO_FIT_EASE = 0.04
DPAD_ZOOM_STEP = 0.85


def _read_mtl_colours(path: str) -> Dict[str, tuple]:
    """Material name -> diffuse colour (Kd, 0-1) from an MTL file."""
    colours, name = {}, None
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            parts = line.strip().split(None, 1)
            if not parts:
                continue
            if parts[0] == "newmtl" and len(parts) > 1:
                name = parts[1].strip()
            elif parts[0] == "Kd" and name is not None and len(parts) > 1:
                colours[name] = tuple(float(x) for x in parts[1].split()[:3])
    return colours


def load_obj_mesh(path: str, max_triangles: int = MODEL_MAX_TRIANGLES) -> Optional[Dict]:
    """Load an OBJ with its material colours, convert to the robot frame, scale to metres and simplify."""
    if not os.path.exists(path):
        return None
    verts, faces, face_mtl, names = [], [], [], [None]
    current, mtllib = 0, None
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if line.startswith("v "):
                parts = line.split()
                verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            elif line.startswith("f "):
                idx = []
                for tok in line.split()[1:]:
                    i = int(tok.split("/")[0])
                    idx.append(i - 1 if i > 0 else len(verts) + i)
                for k in range(1, len(idx) - 1):
                    faces.append((idx[0], idx[k], idx[k + 1]))
                    face_mtl.append(current)
            elif line.startswith("usemtl"):
                name = line[6:].strip()
                if name not in names:
                    names.append(name)
                current = names.index(name)
            elif line.startswith("mtllib") and mtllib is None:
                mtllib = line[6:].strip()
    if not verts or not faces:
        return None

    table = {}
    for candidate in ([os.path.join(os.path.dirname(path), mtllib)] if mtllib else []) + [os.path.splitext(path)[0] + ".mtl"]:
        if os.path.exists(candidate):
            table = _read_mtl_colours(candidate)
            break
    palette = np.array([table.get(n, MODEL_DEFAULT_COLOUR) if n else MODEL_DEFAULT_COLOUR for n in names])
    colours = palette[np.array(face_mtl, dtype=np.int64)]

    v = np.array(verts, dtype=np.float64)
    if MODEL_UP_AXIS == "y":
        v = np.stack([v[:, 0], -v[:, 2], v[:, 1]], axis=1)
    yaw = math.radians(MODEL_YAW_DEG)
    c, s = math.cos(yaw), math.sin(yaw)
    v = np.stack([v[:, 0] * c - v[:, 1] * s, v[:, 0] * s + v[:, 1] * c, v[:, 2]], axis=1)

    height = v[:, 2].max() - v[:, 2].min()
    if 0.4 < height < 3:
        scale = 1.0
    elif 40 <= height < 300:
        scale = 0.01
    elif 400 <= height < 3000:
        scale = 0.001
    else:
        scale = 1.1 / height
    centre = (v.min(axis=0) + v.max(axis=0)) / 2
    v = (v - np.array([centre[0], centre[1], v[:, 2].min()])) * scale

    f = np.array(faces, dtype=np.int64)
    cell = (height * scale) / 60
    for _ in range(10):
        if len(f) <= max_triangles:
            break
        keys = np.round(v / cell).astype(np.int64)
        _, first, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
        inverse = inverse.reshape(-1)
        nf = inverse[f]
        ok = (nf[:, 0] != nf[:, 1]) & (nf[:, 1] != nf[:, 2]) & (nf[:, 0] != nf[:, 2])
        nf, nc = nf[ok], colours[ok]
        _, rows = np.unique(np.sort(nf, axis=1), axis=0, return_index=True)
        rows = np.sort(rows)
        v, f, colours = v[first], nf[rows], nc[rows]
        cell *= 1.4

    a, b, cc = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    n = np.cross(b - a, cc - a)
    norm = np.linalg.norm(n, axis=1)
    valid = norm > 1e-12
    light = np.array([0.4, -0.6, 0.8]) / np.linalg.norm([0.4, -0.6, 0.8])
    shade = 0.35 + 0.65 * np.abs((n[valid] / norm[valid, None]) @ light)
    return {"vertices": v, "faces": f[valid], "shade": shade, "colours": colours[valid]}


def _rgb(c, alpha: int = 255) -> QColor:
    return QColor(int(c[0]), int(c[1]), int(c[2]), int(max(0, min(255, alpha))))


def _dot_size(distance: np.ndarray) -> np.ndarray:
    return np.clip(distance * DOT_PER_M, DOT_MIN_M, DOT_MAX_M)


def _dot_distance(pts: np.ndarray) -> np.ndarray:
    """Distance from the robot that sets a dot's size, for robot frame points."""
    return np.sqrt(pts[:, 0] ** 2 + pts[:, 1] ** 2 + np.maximum(0.0, pts[:, 2] - DOT_FLAT_Z_M) ** 2)


def _dot_cells(pts: np.ndarray, distance: np.ndarray) -> np.ndarray:
    """Unique (level, ix, iy, iz) cells for room frame points. A cell's size grows with distance from the
    robot, from DOT_MIN_M up close to DOT_MAX_M far away, in steps of DOT_LEVEL_RATIO."""
    size = _dot_size(distance)
    level = np.round(np.log(size) / math.log(DOT_LEVEL_RATIO))
    idx = np.floor(pts / (DOT_LEVEL_RATIO ** level)[:, None])
    return np.unique(np.column_stack([level, idx]).astype(np.int32), axis=0)


def _dot_centres(keys: np.ndarray):
    """Centres and cell sizes for (level, ix, iy, iz) cells."""
    cell = DOT_LEVEL_RATIO ** keys[:, 0].astype(np.float64)
    return (keys[:, 1:].astype(np.float64) + 0.5) * cell[:, None], cell


def _dot_colour(z: np.ndarray) -> np.ndarray:
    """Room dot colour by height: red at the floor through orange, yellow, green and cyan to blue."""
    heights = np.array([h for h, _ in DOT_HEIGHT_COLOURS])
    cols = np.array([c for _, c in DOT_HEIGHT_COLOURS], dtype=np.float64)
    return np.stack([np.interp(z, heights, cols[:, i]) for i in range(3)], axis=1)


class DotStore:
    """Room dot cells (level, ix, iy, iz) with the time each was last seen, held in numpy arrays
    so a long parked history stays quick to update and draw."""

    def __init__(self):
        self.keys = np.empty((0, 4), dtype=np.int32)
        self.times = np.empty(0, dtype=np.float64)

    def __len__(self) -> int:
        return len(self.times)

    def __bool__(self) -> bool:
        return len(self.times) > 0

    def clear(self):
        self.__init__()

    @staticmethod
    def _codes(keys: np.ndarray) -> np.ndarray:
        k = keys.astype(np.int64)
        return ((k[:, 0] + 128) << 48) | ((k[:, 1] + 32768) << 32) | ((k[:, 2] + 32768) << 16) | (k[:, 3] + 32768)

    def set(self, keys: np.ndarray, times: np.ndarray):
        """Replace the contents; cells that appear more than once keep their latest time."""
        if len(keys) == 0:
            self.clear()
            return
        codes = self._codes(keys)
        order = np.lexsort((times, codes))
        sorted_codes = codes[order]
        last = np.append(sorted_codes[1:] != sorted_codes[:-1], True)
        keep = order[last]
        self.keys, self.times = keys[keep].astype(np.int32), times[keep].astype(np.float64)

    def add(self, keys: np.ndarray, now: float):
        self.set(np.concatenate([self.keys, keys.astype(np.int32)]),
                 np.concatenate([self.times, np.full(len(keys), now)]))

    def codes(self) -> np.ndarray:
        return self._codes(self.keys)

    def keep(self, mask: np.ndarray):
        if not mask.all():
            self.keys, self.times = self.keys[mask], self.times[mask]

    def expire(self, now: float, life: float):
        self.keep(now - self.times <= life)


def _seen_past(rel: np.ndarray, scan: np.ndarray) -> np.ndarray:
    """Which remembered points the new scan looks straight past, so whatever was there has gone.
    Both are relative to the sensor. A point only counts when the scan reaches well beyond it in
    every neighbouring direction too, which keeps edges and thin table legs."""
    def bins(p):
        r = np.maximum(np.linalg.norm(p, axis=1), 1e-6)
        az = ((np.arctan2(p[:, 0], p[:, 1]) + math.pi) / (2 * math.pi) * CLEAR_AZ_BINS).astype(np.int64) % CLEAR_AZ_BINS
        el = (np.arcsin(np.clip(p[:, 2] / r, -1, 1)) / math.pi + 0.5) * CLEAR_EL_BINS
        return np.clip(el.astype(np.int64), 0, CLEAR_EL_BINS - 1), az, r

    reach = np.full((CLEAR_EL_BINS, CLEAR_AZ_BINS), np.inf)
    el, az, r = bins(scan)
    np.minimum.at(reach, (el, az), r)
    padded = np.pad(np.pad(reach, ((0, 0), (1, 1)), mode="wrap"), ((1, 1), (0, 0)), constant_values=np.inf)
    around = np.stack([padded[1 + i:1 + i + CLEAR_EL_BINS, 1 + j:1 + j + CLEAR_AZ_BINS]
                       for i in (-1, 0, 1) for j in (-1, 0, 1)])
    nearest, filled = around.min(axis=0), np.isfinite(around).sum(axis=0)
    el, az, r = bins(rel)
    return (filled[el, az] >= CLEAR_MIN_BINS) & (nearest[el, az] > r + CLEAR_MARGIN_M)


class PersonTrack:
    """A tracked mover: filtered centre, smoothed heading, walking speed, gait phase and trail.

    The centre only follows small movements slowly so sensor noise doesn't
    make a standing person walk on the spot. The drawn position eases toward
    a short prediction so figures glide between 10 Hz scans.
    """

    def __init__(self, track_id: int, centre, now: float):
        self.id = track_id
        self.centre = np.array(centre, dtype=np.float64)
        self.display = self.centre.copy()
        self.origin = self.centre.copy()
        self.heading = np.array([0.0, 1.0])
        self.velocity = np.zeros(2)
        self.speed = 0.0
        self.phase = 0.0
        self.first_seen = now
        self.last_seen = now
        self.last_moved = now
        self.anchor = self.centre.copy()
        self.confirmed = False
        self.camera_confirmed = False
        self.pop_start: Optional[float] = None
        self.trail: deque = deque()
        self.detection: Dict = {}
        self.height = 0.0

    def predicted(self, now: float, limit: float) -> np.ndarray:
        return self.centre + self.velocity * min(max(0.0, now - self.last_seen), limit)

    def idle(self, now: float) -> bool:
        """Hasn't moved for so long that it's more likely furniture, unless the camera saw a person."""
        return not self.camera_confirmed and now - self.last_moved > (IDLE_SHORT_S if self.height < SHORT_FIGURE_M
                                                                      else IDLE_TALL_S)

    def visible(self, now: float) -> bool:
        return self.confirmed and now - self.last_seen <= TRACK_VISIBLE_S

    def update(self, detection: Dict, now: float):
        if "centre" in detection:
            measured = np.array(detection["centre"], dtype=np.float64)
        else:
            x0, y0, x1, y1, _ = detection["box"]
            measured = np.array([(x0 + x1) / 2, (y0 + y1) / 2])
        step = measured - self.centre
        if np.linalg.norm(step) < CENTRE_DEADBAND_M:
            self.centre = self.centre + step * CENTRE_CREEP
        else:
            self.centre = measured
        self.detection = detection
        self.last_seen = now
        top = min(FIGURE_MAX_HEIGHT_M, max(FIGURE_MIN_HEIGHT_M, float(detection["box"][4])))
        if self.height <= 0.0:
            self.height = top
        else:
            self.height += (top - self.height) * (0.3 if top > self.height else 0.05)
        if np.linalg.norm(self.centre - self.anchor) > IDLE_MOVE_M:
            self.anchor = self.centre.copy()
            self.last_moved = now
        self.trail.append((self.centre[0], self.centre[1], now))
        while self.trail and now - self.trail[0][2] > TRAIL_SECONDS:
            self.trail.popleft()
        if len(self.trail) > 2:
            a, b = self.trail[max(0, len(self.trail) - 5)], self.trail[-1]
            dx, dy = b[0] - a[0], b[1] - a[1]
            dist = math.hypot(dx, dy)
            dt = max(0.05, b[2] - a[2])
            rate = dist / dt if dist >= STILL_DISTANCE_M else 0.0
            self.speed += (rate - self.speed) * 0.2
            if dist > HEADING_MIN_MOVE_M:
                h = self.heading * 0.8 + np.array([dx, dy]) / dist * 0.2
                self.heading = h / max(1e-6, np.linalg.norm(h))
        self.velocity = self.heading * self.speed
        if detection.get("label") == "PERSON":
            self.camera_confirmed = True
        if not self.confirmed:
            travelled = float(np.linalg.norm(self.centre - self.origin))
            seen_moving = (detection.get("moving") and travelled >= SEEN_MOVING_MIN_M
                           and now - self.first_seen >= SEEN_MOVING_MIN_S)
            self.confirmed = self.camera_confirmed or seen_moving or travelled >= MOVER_MIN_M

    def advance(self, now: float, dt: float):
        target = self.predicted(now, SCAN_INTERVAL_S * 1.5)
        self.display += (target - self.display) * min(1.0, dt * DISPLAY_EASE)
        self.phase += dt * self.speed * 5.5


class LidarSceneMixin:
    """Scan data, tracking, camera and the QPainter overlay shared by both lidar views."""

    def _init_scene(self, model_triangles: int = MODEL_MAX_TRIANGLES):
        self.has_scan = False
        self.scan_version = 0
        self.voxels = DotStore()
        self.dot_life = VOXEL_LIFETIME_S
        self._past = np.empty(0, dtype=np.int64)
        self.pose = np.zeros(3)
        self.shown_pose = np.zeros(3)
        self.pose_speed = 0.0
        self._lead = (1.0, 0.0, 0.0, 0.0)
        self.brake: Optional[Dict] = None
        self.strip: Optional[Dict] = None
        self._strip_reach = 0.0
        self.tracks: Dict[int, PersonTrack] = {}
        self._next_track = 0
        self.last_scan_time = -10.0
        self.preset = "chase"
        self.target = np.array(VIEW_PRESETS["chase"]["target"])
        self.yaw_offset = 0.0
        self.pitch = DEFAULT_PITCH
        self.distance = DEFAULT_DISTANCE
        self.auto_fit = True
        self._fit_scale = 1.0
        self._fade_goal: Optional[float] = None
        self._fade_far: Optional[float] = None
        self._yaw = 0.0
        self._drag_pos: Optional[QPointF] = None
        self.focus_track: Optional[int] = None
        self.ceiling = CeilingFinder()
        self.nearest_object: Optional[float] = None
        self.sensor_pos = np.array(SENSOR_POS, dtype=np.float64)
        self.head_pan_deg = 0.0
        self.head_tilt = 0.0
        self._head_glide = None
        self.notice: Optional[tuple] = None
        self.empty_message = ("NO LIDAR CONNECTED", "Check the L2's power and Ethernet cable")
        self._start = time.monotonic()
        self._last_frame = self._start
        self._layer_cache = None
        self.logger = get_logger("lidar_view")
        self._timings: Dict[str, float] = {}
        self._timed_frames = 0
        self._last_timing_log = self._start
        self.frame_times: deque = deque(maxlen=30)
        self.model = None
        self.head_faces = None
        try:
            self.model = load_obj_mesh(MODEL_PATH, model_triangles)
        except Exception:
            self.model = None
        if self.model is not None:
            z = self.model["vertices"][self.model["faces"]][:, :, 2].mean(axis=1)
            self.head_faces = z > MODEL_HEAD_Z_M

    # ---------- data ----------

    def set_scan(self, points: np.ndarray, detections: List[Dict]):
        now = time.monotonic()
        self.last_scan_time = now
        self.scan_version += 1
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)

        shown = self._update_tracks(detections, now)
        in_person = np.zeros(len(pts), dtype=bool)
        for det in shown:
            x0, y0, x1, y1, top = det["box"]
            in_person |= ((pts[:, 0] >= x0) & (pts[:, 0] <= x1) & (pts[:, 1] >= y0) & (pts[:, 1] <= y1)
                          & (pts[:, 2] <= top + 0.1))
        floor = (pts[:, 2] < FLOOR_HEIGHT) & ~in_person
        static = ~floor & ~in_person
        self.has_scan = True

        obstacles = pts[static & (pts[:, 2] <= OBSTACLE_MAX_Z_M)]
        self.nearest_object = float(np.hypot(obstacles[:, 0], obstacles[:, 1]).min()) if len(obstacles) else None
        self._clear_passed(pts[~floor], now)
        old_limit = self.ceiling.limit
        limit = self.ceiling.update(pts, now)
        if limit < old_limit and self.voxels:
            self.voxels.keep(_dot_centres(self.voxels.keys)[0][:, 2] <= limit)
        blocks = pts[static & (pts[:, 2] <= limit)]
        if len(blocks):
            self.voxels.add(_dot_cells(to_room(blocks, self.pose), _dot_distance(blocks)), now)
        self.voxels.expire(now, self.dot_life)
        self._update_fit()

    def _clear_passed(self, scan: np.ndarray, now: float):
        """Drop remembered dots the lidar now sees straight past, two scans running, and coarse dots
        from further away once WALL-E is close enough to see the same place finely."""
        if not self.voxels or len(scan) == 0:
            return
        centres, cell = _dot_centres(self.voxels.keys)
        here = to_robot(centres, self.pose)
        rel = here - self.sensor_pos
        age = now - self.voxels.times
        codes = self.voxels.codes()
        passed = _seen_past(rel, scan - self.sensor_pos) & (age > CLEAR_MIN_AGE_S)
        gone = passed & np.isin(codes, self._past)
        self._past = codes[passed & ~gone]
        fine = _dot_size(_dot_distance(here))
        coarse = (cell > fine * DOT_COARSE_RATIO) & (rel[:, 1] > 0) & (age > CLEAR_MIN_AGE_S)
        self.voxels.keep(~(gone | coarse))

    def move_to(self, pose: np.ndarray, speed: float, restarted: bool):
        """Take WALL-E's new pose in the room. People are kept in the robot frame, so they shift the
        opposite way; the room dots don't need to move at all."""
        if restarted:
            self.voxels.clear()
            self._past = np.empty(0, dtype=np.int64)
            self.shown_pose = np.array(pose, dtype=np.float64)
        old, self.pose, self.pose_speed = self.pose, np.array(pose, dtype=np.float64), speed
        turn = wrap_angle(self.pose[2] - old[2])
        if np.allclose(old[:2], self.pose[:2], atol=1e-6) and abs(turn) < 1e-6:
            return
        c, s = math.cos(-turn), math.sin(-turn)
        rot = np.array([[c, -s], [s, c]])
        offset = to_robot(old[None, :2], self.pose)[0]

        for tr in self.tracks.values():
            tr.centre, tr.display, tr.origin, tr.anchor = (
                rot @ p + offset for p in (tr.centre, tr.display, tr.origin, tr.anchor))
            tr.heading, tr.velocity = rot @ tr.heading, rot @ tr.velocity
            tr.trail = deque((c * x - s * y + offset[0], s * x + c * y + offset[1], t) for x, y, t in tr.trail)

    def _advance_pose(self, now: float, dt: float):
        """Glide the drawn pose between the 10 Hz scans."""
        ahead = self.pose_speed * min(POSE_LEAD_S, max(0.0, now - self.last_scan_time))
        goal = self.pose + np.array([-math.sin(self.pose[2]) * ahead, math.cos(self.pose[2]) * ahead, 0.0])
        gap = goal - self.shown_pose
        gap[2] = wrap_angle(gap[2])
        if np.hypot(gap[0], gap[1]) > POSE_SNAP_M:
            self.shown_pose = goal
        else:
            self.shown_pose = self.shown_pose + gap * min(1.0, dt * DISPLAY_EASE)
        turn = self.pose[2] - self.shown_pose[2]
        self._lead = (math.cos(turn), math.sin(turn), *to_robot(self.pose[None, :2], self.shown_pose)[0])

    def set_head(self, pan_deg: float, tilt: float, now: float):
        """Take the head's latest pan (degrees) and tilt (-1..1, down positive)."""
        last = self._head_glide
        if last is None or now - last["start"] > LIVE_TIMEOUT_S:
            self.head_pan_deg, self.head_tilt = pan_deg, tilt
        gap = now - last["start"] if last else HEAD_GLIDE_MIN_S
        self._head_glide = {"start": now, "time": min(HEAD_GLIDE_MAX_S, max(HEAD_GLIDE_MIN_S, gap)),
                            "from": (self.head_pan_deg, self.head_tilt), "to": (pan_deg, tilt)}

    def _advance_head(self, now: float):
        """Glide the drawn head between the positions that arrive with the 10 Hz scans."""
        g = self._head_glide
        if g is None:
            return
        k = min(1.0, max(0.0, (now - g["start"]) / g["time"]))
        self.head_pan_deg, self.head_tilt = (a + (b - a) * k for a, b in zip(g["from"], g["to"]))

    def _glide(self, x, y):
        """A robot frame position (or arrays of them) from the latest scan, moved to match the drawn pose."""
        c, s, dx, dy = self._lead
        return c * x - s * y + dx, s * x + c * y + dy

    def _dot_max_px(self) -> float:
        """Largest a dot is drawn. Smaller in the eye view, where things right in front fill the screen."""
        return DOT_MAX_PX_EYE if self.preset == "eye" else DOT_MAX_PX

    def _dots_in_view(self):
        """Room dot centres in front of the drawn WALL-E, and their cell sizes."""
        centres, cell = _dot_centres(self.voxels.keys)
        return to_robot(centres, self.shown_pose), cell

    # ---------- auto-brake strip ----------

    def _strip_state(self):
        """(length, colour, alert) of the auto-brake strip: how far WALL-E takes to stop from his current
        speed, or up to the obstacle holding him back. Zero length hides it."""
        b, st = self.brake, self.strip
        if not b or not st or b.get("speed") is None:
            return 0.0, STRIP_COL, False
        gap, speed = b.get("gap"), b["speed"]
        if gap is not None and gap <= 0.0 and b.get("holding"):
            return st["buffer_m"], DANGER_COL, True
        if speed <= 0.02:
            return 0.0, STRIP_COL, False
        reach = speed * st["reaction_s"] + speed * speed / (2.0 * st["decel_mps2"]) + st["buffer_m"]
        if gap is not None:
            reach = min(reach, gap + st["buffer_m"])
        alert = gap is not None and bool(b.get("limiting"))
        return reach, PALETTE["unknown"] if alert else STRIP_COL, alert

    def _advance_strip(self, dt: float):
        self._strip_reach += (self._strip_state()[0] - self._strip_reach) * min(1.0, dt * STRIP_EASE)

    def _strip_quads(self) -> List[np.ndarray]:
        """Two side lines and the stopping line on the floor, as 4-corner polygons."""
        if self._strip_reach < STRIP_MIN_M or not self.strip:
            return []
        w, y0 = self.strip["half_width_m"], self.strip["front_m"]
        y1, z = y0 + self._strip_reach, 0.005

        def quad(xa, ya, xb, yb):
            return np.array([[xa, ya, z], [xb, ya, z], [xb, yb, z], [xa, yb, z]], dtype=np.float64)

        return [quad(-w, y0, -w + 0.015, y1), quad(w - 0.015, y0, w, y1), quad(-w, y1 - 0.025, w, y1)]

    def _draw_strip_label(self, painter: QPainter, cam):
        _, colour, alert = self._strip_state()
        if not alert or self._strip_reach < STRIP_MIN_M:
            return
        p = self._p1(cam, (self.strip["half_width_m"], self.strip["front_m"] + self._strip_reach, 0))
        if p:
            font = QFont("Arial")
            font.setPixelSize(12)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(_rgb(colour, 230))
            gap = self.brake["gap"]
            painter.drawText(QPointF(p[0] + 6, p[1] + 4), "STOP" if gap <= 0 else f"{gap:.1f} m")

    def _update_fit(self):
        """How much of the preset view the surroundings need: the distance that covers most room dots
        and every tracked person, as a fraction of AUTO_FIT_FULL_M (1 = the full preset view).
        Also measures how far away the far side of the room is, for the distance fade."""
        if not self.voxels:
            return
        centres, _ = _dot_centres(self.voxels.keys)
        dist = np.hypot(centres[:, 0] - self.pose[0], centres[:, 1] - self.pose[1])
        extent, far = (float(d) for d in np.percentile(dist, (AUTO_FIT_PERCENTILE, FADE_PERCENTILE)))
        self._fade_goal = min(FADE_FAR_MAX_M, max(FADE_FAR_MIN_M, far))
        for tr in self.visible_tracks():
            extent = max(extent, float(np.hypot(tr.display[0], tr.display[1])))
        self._fit_scale = min(1.0, max(AUTO_FIT_MIN_M, extent) * AUTO_FIT_MARGIN / AUTO_FIT_FULL_M)

    def _advance_fade(self, dt: float):
        """Ease the distance fade towards the size of the room."""
        if self._fade_goal is None:
            return
        if self._fade_far is None:
            self._fade_far = self._fade_goal
        self._fade_far += (self._fade_goal - self._fade_far) * min(1.0, dt / FADE_SETTLE_S)

    def _dot_fade(self):
        """(start distance, end distance, brightness at the end) of the distance fade in this view."""
        if self.preset == "top":
            return FADE_TOP
        far = self._fade_far or FADE_FAR_MAX_M
        return far * FADE_START, far, FADE_DIM

    def _fit_goal(self):
        """Camera distance and target for the current preset scaled to the surroundings."""
        preset = VIEW_PRESETS[self.preset]
        distance = max(ZOOM_MIN_M, preset["distance"] * self._fit_scale)
        target = np.array(preset["target"], dtype=np.float64) * np.array([1.0, self._fit_scale, 1.0])
        return distance, target

    def set_dot_life(self, life: float, now: float):
        """How long room dots stay. Ages are rescaled so every dot keeps its current brightness
        and carries on fading at the new rate."""
        if life == self.dot_life:
            return
        if self.voxels:
            self.voxels.times = now - (now - self.voxels.times) * (life / self.dot_life)
            self.scan_version += 1
        self.dot_life = life

    def _update_tracks(self, detections: List[Dict], now: float) -> List[Dict]:
        """Match detections to tracks (closest pairs first) and return the detections of confirmed tracks.
        A track survives TRACK_KEEP_S without a match, so someone briefly hidden keeps their identity."""
        centres = []
        for det in detections:
            if "centre" in det:
                centres.append(np.array(det["centre"], dtype=np.float64))
            else:
                x0, y0, x1, y1, _ = det["box"]
                centres.append(np.array([(x0 + x1) / 2, (y0 + y1) / 2]))
        pairs = []
        for i, c in enumerate(centres):
            for tid, tr in self.tracks.items():
                gap = min(1.0, now - tr.last_seen)
                d = float(np.linalg.norm(tr.predicted(now, 1.0) - c))
                if d < TRACK_MATCH_M + gap * TRACK_MATCH_GROWTH_M:
                    pairs.append((d, i, tid))
        pairs.sort()
        assigned: Dict[int, int] = {}
        used = set()
        for _, i, tid in pairs:
            if i in assigned or tid in used:
                continue
            assigned[i] = tid
            used.add(tid)
        shown = []
        for i, det in enumerate(detections):
            tid = assigned.get(i)
            if tid is None:
                tid = self._next_track
                self._next_track += 1
                self.tracks[tid] = PersonTrack(tid, centres[i], now)
            tr = self.tracks[tid]
            tr.update(det, now)
            if tr.confirmed:
                if tr.pop_start is None:
                    tr.pop_start = now
                shown.append(det)
        for tid in list(self.tracks):
            if now - self.tracks[tid].last_seen > TRACK_KEEP_S:
                del self.tracks[tid]
        return shown

    def set_sensor_pos(self, pos):
        pos = np.asarray(pos, dtype=np.float64)
        if np.allclose(pos, self.sensor_pos, atol=1e-4):
            return
        self.sensor_pos = pos
        self._sensor_moved()

    def _sensor_moved(self):
        """Hook for renderers that cache geometry built around the sensor."""

    def show_notice(self, text: str, colour: tuple):
        self.notice = (text, colour, time.monotonic() + NOTICE_SECONDS)

    def visible_tracks(self, now: Optional[float] = None) -> List[PersonTrack]:
        now = time.monotonic() if now is None else now
        return [t for t in self.tracks.values() if t.visible(now)]

    def advance_tracks(self, now: float, dt: float):
        for tr in self.tracks.values():
            tr.advance(now, dt)
        self._advance_pose(now, dt)
        self._advance_head(now)
        self._advance_fade(dt)
        self._advance_strip(dt)

    def nearest_person(self) -> Optional[float]:
        dists = [t.detection.get("distance") for t in self.visible_tracks()]
        dists = [d for d in dists if d is not None]
        return min(dists) if dists else None

    def clear(self):
        self.has_scan = False
        self.voxels.clear()
        self.tracks.clear()
        self.scan_version += 1
        self.nearest_object = None
        self._past = np.empty(0, dtype=np.int64)
        self._fade_goal = self._fade_far = None
        self.ceiling.reset()
        self.brake = None
        self._strip_reach = 0.0
        self.update()

    def tracked_count(self) -> int:
        return len(self.visible_tracks())

    # ---------- camera ----------

    def reset_view(self):
        preset = VIEW_PRESETS[self.preset]
        self.yaw_offset = 0.0
        self.pitch = preset["pitch"]
        if self.preset != "eye":
            self.distance, self.target = self._fit_goal()
        self.auto_fit = True
        self.update()

    def next_view(self, step: int = 1) -> str:
        self.preset = VIEW_ORDER[(VIEW_ORDER.index(self.preset) + step) % len(VIEW_ORDER)]
        self.reset_view()
        return self.preset

    def set_focus(self, track_id: Optional[int]):
        self.focus_track = track_id

    def mousePressEvent(self, event):
        self._drag_pos = event.position()

    def zoom(self, factor: float):
        """Scale the camera distance; the eye view has a fixed position so it doesn't zoom."""
        if self.preset == "eye":
            return
        self.distance = min(ZOOM_MAX_M, max(ZOOM_MIN_M, self.distance * factor))
        self.auto_fit = False
        self.update()

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None:
            self._drag_to(event.position())

    def _drag_to(self, pos: QPointF):
        """Orbit the chase view. The top view stays the right way up and the eye view follows the head."""
        delta = pos - self._drag_pos
        self._drag_pos = pos
        if self.preset != "chase":
            return
        self.yaw_offset += delta.x() * 0.006
        self.pitch = min(1.35, max(0.12, self.pitch + delta.y() * 0.004))
        self.update()

    def mouseReleaseEvent(self, event):
        self._drag_pos = None

    def mouseDoubleClickEvent(self, event):
        self.reset_view()

    def wheelEvent(self, event):
        self.zoom(0.9 if event.angleDelta().y() > 0 else 1.1)

    def _camera(self):
        """Camera position, forward, right and up vectors, and focal length. The top view is a flat map,
        so its focal length is simply pixels per metre."""
        if self.auto_fit and self.preset != "eye":
            distance, target = self._fit_goal()
            self.distance += (distance - self.distance) * AUTO_FIT_EASE
            self.target = self.target + (target - self.target) * AUTO_FIT_EASE
        self._yaw += (self.yaw_offset - self._yaw) * CAMERA_EASE
        if self.preset == "eye":
            self._yaw = math.radians(self.head_pan_deg)
            pitch = self.pitch + math.radians(self.head_tilt * HEAD_TILT_RANGE_DEG)
            pos = HEAD_POS.astype(np.float64)
            fwd = np.array([math.sin(self._yaw) * math.cos(pitch), math.cos(self._yaw) * math.cos(pitch),
                            -math.sin(pitch)])
        elif self.preset == "top":
            pos = self.target + np.array([0.0, 0.0, self.distance])
            right = np.array([math.cos(self._yaw), math.sin(self._yaw), 0.0])
            up = np.array([-math.sin(self._yaw), math.cos(self._yaw), 0.0])
            focal = (self.height() / 2) / (self.distance * math.tan(math.radians(FIELD_OF_VIEW_DEG) / 2))
            return pos, np.array([0.0, 0.0, -1.0]), right, up, focal
        else:
            horizontal = self.distance * math.cos(self.pitch)
            pos = self.target + np.array([math.sin(self._yaw) * horizontal, -math.cos(self._yaw) * horizontal,
                                          self.distance * math.sin(self.pitch)])
            fwd = self.target - pos
        fwd = fwd / np.linalg.norm(fwd)
        right = np.cross(fwd, [0.0, 0.0, 1.0])
        right /= np.linalg.norm(right)
        up = np.cross(right, fwd)
        focal = (self.height() / 2) / math.tan(math.radians(FIELD_OF_VIEW_DEG) / 2)
        return pos, fwd, right, up, focal

    def _project(self, cam, pts: np.ndarray):
        """Screen x, y, depth, pixels-per-metre and validity for an (N, 3) array."""
        pos, fwd, right, up, focal = cam
        v = pts - pos
        z = v @ fwd
        valid = z > 0.2
        zs = np.ones(len(z)) if self.preset == "top" else np.where(valid, z, 1.0)
        sx = self.width() / 2 + (v @ right) / zs * focal
        sy = self.height() / 2 - (v @ up) / zs * focal
        return sx, sy, z, focal / zs, valid

    def _p1(self, cam, p):
        sx, sy, z, scale, valid = self._project(cam, np.array([p], dtype=np.float64))
        return (sx[0], sy[0], z[0], scale[0]) if valid[0] else None

    # ---------- drawing helpers ----------

    def _polyline(self, painter: QPainter, cam, pts: np.ndarray):
        sx, sy, _, _, valid = self._project(cam, pts)
        path = QPainterPath()
        pen_down = False
        for x, y, ok in zip(sx, sy, valid):
            if not ok:
                pen_down = False
                continue
            if pen_down:
                path.lineTo(x, y)
            else:
                path.moveTo(x, y)
                pen_down = True
        painter.drawPath(path)

    def _floor_polygon(self, painter: QPainter, cam, pts: np.ndarray, fill: Optional[QColor], edge: QColor,
                       width: float = 1.0):
        sx, sy, _, _, valid = self._project(cam, pts)
        if not valid.all():
            return
        painter.setPen(QPen(edge, width))
        painter.setBrush(fill if fill is not None else Qt.BrushStyle.NoBrush)
        painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in zip(sx, sy)]))
        painter.setBrush(Qt.BrushStyle.NoBrush)

    def _draw_box(self, painter: QPainter, cam, mn, mx, top_fill: QColor, side_fill: QColor, edge: QColor):
        corners = np.array([[mn[0], mn[1], mn[2]], [mx[0], mn[1], mn[2]], [mx[0], mx[1], mn[2]], [mn[0], mx[1], mn[2]],
                            [mn[0], mn[1], mx[2]], [mx[0], mn[1], mx[2]], [mx[0], mx[1], mx[2]], [mn[0], mx[1], mx[2]]])
        sx, sy, z, _, valid = self._project(cam, corners)
        if not valid.all():
            return
        faces = [(0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7), (4, 5, 6, 7)]
        painter.setPen(QPen(edge, 1))
        for face in sorted(faces, key=lambda fc: -sum(z[i] for i in fc)):
            painter.setBrush(top_fill if face[0] == 4 else side_fill)
            painter.drawPolygon(QPolygonF([QPointF(sx[i], sy[i]) for i in face]))
        painter.setBrush(Qt.BrushStyle.NoBrush)

    @staticmethod
    def _ring_points(radius: float) -> np.ndarray:
        """Floor arc in front of the sensor at a distance from WALL-E's centre, inside the lidar's view."""
        half = math.radians(DOME_HALF_ANGLE_DEG) - RING_INSET_RAD
        ang = np.linspace(-half, half, 64)
        return np.stack([np.sin(ang) * radius, np.cos(ang) * radius, np.full(len(ang), 0.003)], axis=1)

    def _draw_ring_labels(self, painter: QPainter, cam):
        if self.preset == "eye":
            return
        font = QFont("Arial")
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(_rgb(RING_COL, 255 * RING_LABEL_ALPHA))
        for r in RING_RADII_M:
            p = self._p1(cam, (math.sin(RING_LABEL_ANGLE_RAD) * r, math.cos(RING_LABEL_ANGLE_RAD) * r, 0))
            if p:
                painter.drawText(QPointF(p[0] + 4, p[1] - 3), f"{r:g} m")

    def _label(self, painter: QPainter, x: float, y: float, text: str, colour: QColor, border: bool = True):
        font = QFont("Arial")
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        w = painter.fontMetrics().horizontalAdvance(text) + 14
        rect = QRectF(x - w / 2, y - 22, w, 20)
        painter.setPen(QPen(colour, 1.5) if border else Qt.PenStyle.NoPen)
        painter.setBrush(QColor(10, 12, 13, 217))
        painter.drawRoundedRect(rect, 5, 5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(colour)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    # ---------- layers ----------

    def _cached_layers(self):
        """Background gradient and vignette, rendered once per widget size."""
        size = (self.width(), self.height())
        if self._layer_cache is None or self._layer_cache[0] != size:
            w, h = size
            bg = QPixmap(w, h)
            p = QPainter(bg)
            grad = QLinearGradient(0, 0, 0, h)
            grad.setColorAt(0, QColor(PALETTE["bg"][0]))
            grad.setColorAt(1, QColor(PALETTE["bg"][1]))
            p.fillRect(0, 0, w, h, QBrush(grad))
            p.end()
            vig = QPixmap(w, h)
            vig.fill(Qt.GlobalColor.transparent)
            p = QPainter(vig)
            rad = QRadialGradient(w / 2, h / 2, w * 0.62)
            rad.setColorAt(0.0, QColor(0, 0, 0, 0))
            rad.setColorAt(min(0.95, h * 0.35 / (w * 0.62)), QColor(0, 0, 0, 0))
            rad.setColorAt(1.0, QColor(0, 0, 0, VIGNETTE_ALPHA))
            p.fillRect(0, 0, w, h, QBrush(rad))
            p.end()
            self._layer_cache = (size, bg, vig)
        return self._layer_cache[1], self._layer_cache[2]

    def _draw_trails_and_rings(self, painter: QPainter, cam, now: float):
        for tr in self.visible_tracks(now):
            rgb = PALETTE["person"] if tr.camera_confirmed else PALETTE["unknown"]
            if len(tr.trail) > 1:
                trail = np.array(tr.trail, dtype=np.float64)
                n = len(trail)
                sx, sy, _, _, valid = self._project(cam, np.column_stack([*self._glide(trail[:, 0], trail[:, 1]), np.zeros(n)]))
                for i in range(1, n):
                    if valid[i - 1] and valid[i]:
                        painter.setPen(QPen(_rgb(rgb, 255 * 0.36 * i / n), 2.5))
                        painter.drawLine(QPointF(sx[i - 1], sy[i - 1]), QPointF(sx[i], sy[i]))
            x, y = self._glide(*tr.display)
            ang = np.linspace(0, 2 * math.pi, 41)
            ring = np.stack([x + np.cos(ang) * 0.38, y + np.sin(ang) * 0.38, np.zeros(41)], axis=1)
            self._floor_polygon(painter, cam, ring, None, _rgb(rgb, 90), 2)
            pulse = now - tr.pop_start if tr.pop_start is not None else POP_SECONDS
            if pulse < POP_SECONDS:
                r = 0.38 + pulse * 1.2
                ring = np.stack([x + np.cos(ang) * r, y + np.sin(ang) * r, np.zeros(41)], axis=1)
                self._floor_polygon(painter, cam, ring, None, _rgb(rgb, 205 * (1 - pulse / POP_SECONDS)), 2)

    def _figure_parts(self, tr: PersonTrack):
        """Limbs, body and head of a walking figure as (end, end, radius) capsules, scaled to the
        person's measured height."""
        c = self._glide(*tr.display)
        cos_t, sin_t = self._lead[:2]
        hx, hy = (float(v) for v in tr.heading)
        f = (hx * cos_t - hy * sin_t, hx * sin_t + hy * cos_t)
        side = (f[1], -f[0])
        k = tr.height / FIGURE_HEIGHT_M
        stride = min(1.0, tr.speed / 0.4)
        swing = stride * 0.5 * math.sin(tr.phase)
        bob = abs(math.sin(tr.phase)) * 0.03 * stride
        hip_z, sh_z = 0.9 + bob, 1.38 + bob

        def at(sd, fw, z):
            return (c[0] + (side[0] * sd + f[0] * fw) * k, c[1] + (side[1] * sd + f[1] * fw) * k, z * k)

        parts = []
        for s in (-1, 1):
            a = swing * s
            hip = at(0.1 * s, 0, hip_z)
            knee = at(0.1 * s, math.sin(a) * 0.45, hip_z - math.cos(a) * 0.45)
            foot = at(0.1 * s, math.sin(a) * 0.45 + math.sin(a * 0.4) * 0.42, 0.04)
            parts += [(hip, knee, 0.075 * k), (knee, foot, 0.065 * k)]
            b = -swing * s * 0.9
            shoulder = at(0.21 * s, 0, sh_z)
            elbow = at(0.25 * s, math.sin(b) * 0.28, sh_z - math.cos(b) * 0.28)
            hand = at(0.26 * s, math.sin(b) * 0.28 + math.sin(b + 0.35) * 0.27,
                      sh_z - 0.28 - math.cos(b + 0.35) * 0.27)
            parts += [(shoulder, elbow, 0.055 * k), (elbow, hand, 0.05 * k)]
        parts.append((at(0, 0, hip_z - 0.02), at(0, 0.02, sh_z), 0.17 * k))
        head = at(0, 0.03, sh_z + 0.27)
        parts.append((head, head, 0.155 * k))
        return parts

    def _draw_figure(self, painter: QPainter, cam, tr: PersonTrack):
        rgb = PALETTE["person"] if tr.camera_confirmed else PALETTE["unknown"]
        parts = self._figure_parts(tr)
        projected = []
        for a, b, r in parts:
            pa, pb = self._p1(cam, a), self._p1(cam, b)
            if pa and pb:
                projected.append(((pa[2] + pb[2]) / 2, pa, pb, r))
        projected.sort(key=lambda item: -item[0])

        dark = tuple(int(v * 0.55) for v in rgb)
        light = tuple(min(255, v + 40) for v in rgb)
        for _, pa, pb, r in projected:
            w = max(2.0, (pa[3] + pb[3]) / 2 * r * 2)
            a_pt, b_pt = QPointF(pa[0], pa[1]), QPointF(pb[0] + 0.01, pb[1])
            pen = QPen(_rgb(dark, 242), w)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(a_pt, b_pt)
            off = w * 0.12
            pen = QPen(_rgb(light, 217), max(1.0, w * 0.45))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(pa[0] - off, pa[1] - off), QPointF(pb[0] - off + 0.01, pb[1] - off))

    def _draw_person_labels(self, painter: QPainter, cam):
        """Distance above each figure; its colour already says whether the camera has confirmed them."""
        for tr in sorted(self.visible_tracks(), key=lambda t: -float(np.linalg.norm(t.display))):
            x, y = self._glide(*tr.display)
            top = self._p1(cam, (x, y, tr.height + 0.06))
            if top:
                colour = _rgb(PALETTE["person"] if tr.camera_confirmed else PALETTE["unknown"])
                self._label(painter, top[0], top[1] - 10, f"{math.hypot(x, y):.1f} m", colour, border=False)

    def _draw_overlay(self, painter: QPainter):
        painter.drawPixmap(0, 0, self._cached_layers()[1])

        if self.has_scan:
            self._draw_height_key(painter)

        if self.notice is not None:
            text, colour, until = self.notice
            if time.monotonic() < until:
                self._label(painter, self.width() / 2, HEADER_INSET + HEADER_HEIGHT + 58, text, _rgb(colour))
            else:
                self.notice = None

        if not self.has_scan:
            title = QFont("Arial")
            title.setPixelSize(28)
            title.setBold(True)
            painter.setFont(title)
            painter.setPen(QColor(theme_manager.get("primary_color")))
            painter.drawText(QRectF(0, self.height() / 2 - 40, self.width(), 36),
                             Qt.AlignmentFlag.AlignCenter, self.empty_message[0])
            sub = QFont("Arial")
            sub.setPixelSize(16)
            painter.setFont(sub)
            painter.setPen(QColor(theme_manager.get("grey_light")))
            painter.drawText(QRectF(0, self.height() / 2 + 2, self.width(), 24),
                             Qt.AlignmentFlag.AlignCenter, self.empty_message[1])

    def _draw_height_key(self, painter: QPainter):
        """Colour bar on the right showing which height each dot colour stands for."""
        top = DOT_HEIGHT_COLOURS[-1][0]
        h = self.height() * 0.4
        x, y = self.width() - 26.0, self.height() * 0.3
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(5, 8, 10, 204))
        painter.drawRoundedRect(QRectF(x - 40, y - 12, 56, h + 24), 8, 8)
        grad = QLinearGradient(0, y + h, 0, y)
        for z, col in DOT_HEIGHT_COLOURS:
            grad.setColorAt(z / top, _rgb(col))
        painter.setBrush(QBrush(grad))
        painter.drawRect(QRectF(x, y, 8, h))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        font = QFont("Arial")
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(QColor(207, 202, 189))
        for z in (0, 1, 2):
            painter.drawText(QRectF(x - 40, y + h - h * z / top - 8, 34, 16),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{z} m")

    def fps(self) -> float:
        if len(self.frame_times) < 2:
            return 0.0
        span = self.frame_times[-1] - self.frame_times[0]
        return (len(self.frame_times) - 1) / span if span > 0 else 0.0

    def _timed(self, name: str, fn, *args):
        t0 = time.perf_counter()
        fn(*args)
        self._timings[name] = self._timings.get(name, 0.0) + (time.perf_counter() - t0)

    def _draw_focus_beam(self, painter: QPainter, cam, now: float):
        tr = self.tracks.get(self.focus_track) if self.focus_track is not None else None
        if tr is None or not tr.visible(now) or self.preset == "eye":
            return
        head = self._p1(cam, tuple(HEAD_POS))
        x, y = self._glide(*tr.display)
        target = self._p1(cam, (x, y, tr.height * 0.8))
        accent = PALETTE["accent"]
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        if head and target:
            for width, alpha in ((14, 26), (7, 60), (2.5, 210)):
                pen = QPen(_rgb(accent, alpha), width)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                painter.drawLine(QPointF(head[0], head[1]), QPointF(target[0], target[1]))
        pulse = 0.5 + 0.08 * math.sin(now * 6)
        ang = np.linspace(0, 2 * math.pi, 41)
        ring = np.stack([x + np.cos(ang) * pulse, y + np.sin(ang) * pulse, np.zeros(41)], axis=1)
        self._floor_polygon(painter, cam, ring, _rgb(accent, 22), _rgb(accent, 220), 2.5)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

    def _draw_figures(self, painter: QPainter, cam):
        for tr in sorted(self.visible_tracks(), key=lambda t: -float(np.linalg.norm(t.display - cam[0][:2]))):
            self._draw_figure(painter, cam, tr)

    def _log_timings(self, now: float):
        if now - self._last_timing_log < TIMING_LOG_INTERVAL_S or not self.has_scan or not self._timed_frames:
            return
        per = {k: 1000 * v / self._timed_frames for k, v in self._timings.items()}
        parts = ", ".join(f"{k} {v:.1f}" for k, v in per.items() if k != "total")
        self.logger.debug("Lidar frame ms (%s): total %.1f (%s), %d dots, %.0f fps",
                          self.RENDERER, per.get("total", 0), parts, len(self.voxels), self.fps())
        self._timings.clear()
        self._timed_frames = 0
        self._last_timing_log = now


class LidarView(LidarSceneMixin, QWidget):
    """QPainter renderer, used when OpenGL is unavailable."""

    RENDERER = "qpainter"

    def __init__(self, parent=None):
        QWidget.__init__(self, parent)
        self._init_scene()

    def _draw_background(self, painter: QPainter, cam):
        painter.drawPixmap(0, 0, self._cached_layers()[0])

        painter.setPen(QPen(PALETTE["grid"], 1))
        ox, oy = np.round(self.shown_pose[:2])
        along = np.linspace(-GRID_HALF_M, GRID_HALF_M, 2 * GRID_HALF_M + 1)
        zero = np.zeros(len(along))
        for i in range(-GRID_HALF_M, GRID_HALF_M + 1):
            for line in (np.stack([zero + ox + i, along + oy, zero], axis=1),
                         np.stack([along + ox, zero + oy + i, zero], axis=1)):
                self._polyline(painter, cam, to_robot(line, self.shown_pose))
        pen = QPen(_rgb(RING_COL, 255 * RING_ALPHA), 1)
        pen.setDashPattern([3, 5])
        painter.setPen(pen)
        for r in RING_RADII_M:
            self._polyline(painter, cam, self._ring_points(r))
        _, colour, alert = self._strip_state()
        for quad in self._strip_quads():
            fill = _rgb(colour, 255 * (STRIP_ALERT_ALPHA if alert else STRIP_ALPHA))
            self._floor_polygon(painter, cam, quad, fill, fill)

    def _draw_blocks(self, painter: QPainter, cam, now: float):
        """Room dots: squares whose real size grows with distance, coloured by height, faded by age and distance."""
        if not self.voxels:
            return
        ages = now - self.voxels.times
        life = np.clip((1 - ages / self.dot_life) / (1 - DOT_FADE_FROM), 0, 1)
        centres, cell = self._dots_in_view()
        near, far, dim = self._dot_fade()
        light = 1 - (1 - dim) * np.clip((np.hypot(centres[:, 0], centres[:, 1]) - near) / (far - near), 0, 1)
        sx, sy, _, scale, valid = self._project(cam, centres)
        size = np.clip(scale * cell * DOT_FILL, 1.0, self._dot_max_px())
        strength = life * light
        bucket = np.clip((strength * 8).astype(int), 0, 7)
        top = DOT_HEIGHT_COLOURS[-1][0]
        band = np.clip((centres[:, 2] / top * 12).astype(int), 0, 11)
        height, start, slope = HEIGHT_LIMITS[self.preset]
        reach = np.hypot(centres[:, 0], centres[:, 1])
        ok = valid & (strength > 0.01) & (centres[:, 2] <= height + slope * np.maximum(0.0, reach - start))

        paths: Dict[tuple, QPainterPath] = {}
        for j in np.nonzero(ok)[0]:
            key = (int(band[j]), int(bucket[j]))
            h = size[j] / 2
            paths.setdefault(key, QPainterPath()).addRect(QRectF(sx[j] - h, sy[j] - h, size[j], size[j]))

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setPen(Qt.PenStyle.NoPen)
        for (band_i, b), path in paths.items():
            path.setFillRule(Qt.FillRule.WindingFill)
            base = _dot_colour(np.array([(band_i + 0.5) / 12 * top]))[0]
            painter.setBrush(_rgb(base, 255 * (b + 0.5) / 8))
            painter.drawPath(path)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    def _draw_robot(self, painter: QPainter, cam, now: float):
        centre = self._p1(cam, (0, 0, 0))
        edge = self._p1(cam, (0.9, 0, 0))
        if centre and edge:
            rx = max(10.0, abs(edge[0] - centre[0]) + 0.9 * centre[3] * 0.3)
            grad = QRadialGradient(centre[0], centre[1], rx)
            grad.setColorAt(0, QColor(0, 0, 0, 190))
            grad.setColorAt(1, QColor(0, 0, 0, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(grad))
            painter.drawEllipse(QPointF(centre[0], centre[1]), rx, rx * 0.5)
            painter.setBrush(Qt.BrushStyle.NoBrush)

        rim = _rgb(PALETTE["accent"], 230)
        if self.model is None:
            self._draw_box(painter, cam, (-0.42, -0.4, 0), (-0.24, 0.4, 0.3), QColor(80, 80, 78, 250), QColor(48, 48, 46, 250), rim)
            self._draw_box(painter, cam, (0.24, -0.4, 0), (0.42, 0.4, 0.3), QColor(80, 80, 78, 250), QColor(48, 48, 46, 250), rim)
            self._draw_box(painter, cam, (-0.24, -0.32, 0.12), (0.24, 0.32, 0.62),
                           QColor(225, 175, 70, 250), QColor(196, 140, 40, 250), rim)
        else:
            v, f, shade = self.model["vertices"].copy(), self.model["faces"], self.model["shade"]
            head = v[:, 2] > MODEL_HEAD_Z_M
            pan = math.radians(self.head_pan_deg)
            v[head, :2] = to_robot(v[head, :2] - MODEL_NECK_XY, (0.0, 0.0, pan)) + MODEL_NECK_XY
            colours = self.model["colours"] * 255
            sx, sy, z, _, valid = self._project(cam, v)
            tri_ok = valid[f].all(axis=1)
            order = np.argsort(-z[f].mean(axis=1))
            painter.setPen(Qt.PenStyle.NoPen)
            for i in order:
                if not tri_ok[i]:
                    continue
                a, b, c = f[i]
                s = shade[i]
                r, g, bl = colours[i] * s
                painter.setBrush(QColor(int(r), int(g), int(bl)))
                painter.drawPolygon(QPolygonF([QPointF(sx[a], sy[a]), QPointF(sx[b], sy[b]), QPointF(sx[c], sy[c])]))
            painter.setBrush(Qt.BrushStyle.NoBrush)

        sp = self.sensor_pos
        self._draw_box(painter, cam, (sp[0] - 0.05, sp[1] - 0.05, sp[2] - 0.06), (sp[0] + 0.05, sp[1] + 0.05, sp[2] + 0.06),
                       QColor(20, 20, 22), QColor(20, 20, 22), QColor(95, 211, 255, 230))

    def paintEvent(self, event):
        now = time.monotonic()
        dt = min(0.1, now - self._last_frame)
        self._last_frame = now
        self.frame_times.append(now)
        t_start = time.perf_counter()
        self.advance_tracks(now, dt)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cam = self._camera()

        self._timed("background", self._draw_background, painter, cam)
        self._timed("trails", self._draw_trails_and_rings, painter, cam, now)
        self._timed("blocks", self._draw_blocks, painter, cam, now)
        self._timed("beam", self._draw_focus_beam, painter, cam, now)
        self._timed("figures", self._draw_figures, painter, cam)
        if self.preset != "eye":
            self._timed("robot", self._draw_robot, painter, cam, now)
        self._timed("labels", self._draw_person_labels, painter, cam)
        self._timed("rings", self._draw_ring_labels, painter, cam)
        self._timed("strip", self._draw_strip_label, painter, cam)
        self._timed("overlay", self._draw_overlay, painter)
        painter.end()
        self._timings["total"] = self._timings.get("total", 0.0) + (time.perf_counter() - t_start)
        self._timed_frames += 1

        self._log_timings(now)


GL_POINTS, GL_LINES, GL_TRIANGLES = 0x0000, 0x0001, 0x0004
GL_BLEND, GL_DEPTH_TEST, GL_PROGRAM_POINT_SIZE = 0x0BE2, 0x0B71, 0x8642
GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA = 0x0302, 0x0303
GL_COLOR_BUFFER_BIT, GL_DEPTH_BUFFER_BIT = 0x4000, 0x0100
GL_FLOAT, GL_LEQUAL = 0x1406, 0x0203
GL_POINT_SPRITE = 0x8861
GL_TEXTURE0, GL_TEXTURE_2D = 0x84C0, 0x0DE1
GL_TEXTURE_MIN_FILTER, GL_TEXTURE_MAG_FILTER, GL_LINEAR = 0x2801, 0x2800, 0x2601
GL_RGBA16F = 0x881A
VERTEX_STRIDE = 28
DOT_STRIDE = 32
MESH_STRIDE = 40
CAPSULE_STRIDE = 16

CAMERA_CONE_LENGTH_M = 6.5
# The scene is drawn off screen at this many times the widget size and scaled down, which smooths every edge
SUPERSAMPLE = 2
DEPTH_EDGES = True
FIGURE_RIM = 0.25

# Every scene shader writes how far away the pixel is into alpha (log scale, 1 = nothing there),
# which the final pass reads to darken the outline where one thing stands in front of another
DEPTH_TO_ALPHA = """
float depth_alpha(float d) { return clamp((log2(max(d, 0.07)) + 4.0) / 11.0, 0.0, 0.99); }
"""

LINE_VERTEX_SHADER = """
#version 120
attribute vec3 a_pos;
attribute vec4 a_col;
uniform mat4 u_mvp;
varying vec4 v_col;
void main() {
    gl_Position = u_mvp * vec4(a_pos, 1.0);
    v_col = a_col;
}
"""

LINE_FRAGMENT_SHADER = """
#version 120
varying vec4 v_col;
void main() { gl_FragColor = v_col; }
"""

DOT_VERTEX_SHADER = """
#version 120
attribute vec3 a_pos;
attribute vec3 a_col;
attribute float a_size;
attribute float a_seen;
uniform mat4 u_mvp;
uniform vec4 u_depth;
uniform vec3 u_fog;
uniform float u_focal;
uniform float u_max_size;
uniform float u_now;
uniform float u_life;
uniform float u_fade_from;
uniform vec2 u_here;
uniform vec3 u_dim;
uniform vec3 u_high;
varying vec3 v_col;
varying float v_depth;
void main() {
    gl_Position = u_mvp * vec4(a_pos, 1.0);
    float age = clamp((u_now - a_seen) / u_life, 0.0, 1.0);
    float keep = 1.0 - smoothstep(u_fade_from, 1.0, age);
    float away = distance(a_pos.xy, u_here);
    float reach = clamp((away - u_dim.x) / (u_dim.y - u_dim.x), 0.0, 1.0);
    v_col = mix(u_fog, a_col, keep * mix(1.0, u_dim.z, reach));
    v_depth = dot(u_depth, vec4(a_pos, 1.0));
    float size = a_size * (0.35 + 0.65 * keep) * u_focal / max(gl_Position.w, 0.1);
    gl_PointSize = clamp(size, 1.5, u_max_size);
    if (a_pos.z > u_high.x + u_high.z * max(0.0, away - u_high.y)) gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
}
"""

DOT_FRAGMENT_SHADER = """
#version 120
varying vec3 v_col;
varying float v_depth;
""" + DEPTH_TO_ALPHA + """
void main() {
    vec2 d = gl_PointCoord * 2.0 - 1.0;
    if (dot(d, d) > 1.0) discard;
    gl_FragColor = vec4(v_col, depth_alpha(v_depth));
}
"""

MESH_VERTEX_SHADER = """
#version 120
attribute vec3 a_pos;
attribute vec3 a_nrm;
attribute vec4 a_col;
uniform mat4 u_mvp;
uniform vec4 u_depth;
varying vec3 v_nrm;
varying vec3 v_pos;
varying vec3 v_col;
varying float v_depth;
void main() {
    gl_Position = u_mvp * vec4(a_pos, 1.0);
    v_nrm = a_nrm;
    v_pos = a_pos;
    v_col = a_col.rgb;
    v_depth = dot(u_depth, vec4(a_pos, 1.0));
}
"""

# One limb of a figure: a unit capsule stretched between two ends. a_dir is the surface direction
# (z along the limb) and a_end picks the end it belongs to
CAPSULE_VERTEX_SHADER = """
#version 120
attribute vec3 a_dir;
attribute float a_end;
uniform mat4 u_mvp;
uniform vec4 u_depth;
uniform vec3 u_a;
uniform vec3 u_b;
uniform float u_radius;
uniform vec3 u_col;
varying vec3 v_nrm;
varying vec3 v_pos;
varying vec3 v_col;
varying float v_depth;
void main() {
    vec3 along = u_b - u_a;
    float len = length(along);
    along = len > 0.0001 ? along / len : vec3(0.0, 0.0, 1.0);
    vec3 side = normalize(cross(along, abs(along.x) < 0.9 ? vec3(1.0, 0.0, 0.0) : vec3(0.0, 1.0, 0.0)));
    vec3 other = cross(along, side);
    v_nrm = side * a_dir.x + other * a_dir.y + along * a_dir.z;
    v_pos = mix(u_a, u_b, a_end) + v_nrm * u_radius;
    v_col = u_col;
    gl_Position = u_mvp * vec4(v_pos, 1.0);
    v_depth = dot(u_depth, vec4(v_pos, 1.0));
}
"""

MESH_FRAGMENT_SHADER = """
#version 120
varying vec3 v_nrm;
varying vec3 v_pos;
varying vec3 v_col;
varying float v_depth;
uniform vec3 u_light;
uniform vec3 u_eye;
uniform vec3 u_rim;
uniform float u_spec;
""" + DEPTH_TO_ALPHA + """
void main() {
    vec3 n = normalize(v_nrm);
    vec3 v = normalize(u_eye - v_pos);
    if (dot(n, v) < 0.0) n = -n;
    float diff = 0.3 + 0.7 * max(dot(n, u_light), 0.0);
    float spec = pow(max(dot(reflect(-u_light, n), v), 0.0), 24.0) * u_spec;
    float rim = pow(1.0 - max(dot(n, v), 0.0), 2.5) * 0.9;
    gl_FragColor = vec4(v_col * diff + vec3(spec) + rim * u_rim, depth_alpha(v_depth));
}
"""

FINAL_VERTEX_SHADER = """
#version 120
attribute vec3 a_pos;
varying vec2 v_uv;
void main() {
    gl_Position = vec4(a_pos.xy, 0.0, 1.0);
    v_uv = a_pos.xy * 0.5 + 0.5;
}
"""

FINAL_FRAGMENT_SHADER = """
#version 120
varying vec2 v_uv;
uniform sampler2D u_tex;
uniform vec2 u_pixel;
uniform float u_edges;
void main() {
    vec4 c = texture2D(u_tex, v_uv);
    float shade = 0.0;
    if (u_edges > 0.5) {
        float here = c.a * 11.0;
        for (int i = 0; i < 8; i++) {
            float a = float(i) * 0.785398;
            vec2 way = vec2(cos(a), sin(a)) * u_pixel;
            shade += clamp(here - texture2D(u_tex, v_uv + way * 1.3).a * 11.0 - 0.012, 0.0, 0.25);
            shade += 0.7 * clamp(here - texture2D(u_tex, v_uv + way * 2.8).a * 11.0 - 0.02, 0.0, 0.25);
        }
        shade *= c.a > 0.995 ? 0.5 : 2.4;
    }
    gl_FragColor = vec4(c.rgb * exp(-shade), 1.0);
}
"""

SCREEN_QUAD = np.array([[-1, -1, 0], [1, -1, 0], [1, 1, 0], [-1, -1, 0], [1, 1, 0], [-1, 1, 0]], dtype=np.float32)


def _verts(pos: np.ndarray, rgba: np.ndarray) -> np.ndarray:
    """Interleaved float32 vertices: x, y, z, r, g, b, a."""
    pos = np.asarray(pos, dtype=np.float32).reshape(-1, 3)
    out = np.empty((len(pos), 7), dtype=np.float32)
    out[:, :3] = pos
    out[:, 3:7] = np.broadcast_to(np.asarray(rgba, dtype=np.float32), (len(pos), 4))
    return out


def _mesh_verts(pos: np.ndarray, nrm: np.ndarray, rgba) -> np.ndarray:
    """Interleaved float32 mesh vertices: x, y, z, nx, ny, nz, r, g, b, a."""
    pos = np.asarray(pos, dtype=np.float32).reshape(-1, 3)
    out = np.empty((len(pos), 10), dtype=np.float32)
    out[:, :3] = pos
    out[:, 3:6] = np.asarray(nrm, dtype=np.float32).reshape(-1, 3)
    out[:, 6:10] = np.broadcast_to(np.asarray(rgba, dtype=np.float32), (len(pos), 4))
    return out


def _quads_to_tris(c0, c1, c2, c3) -> np.ndarray:
    return np.stack([c0, c1, c2, c0, c2, c3], axis=1).reshape(-1, 3)


def _quads_to_lines(c0, c1, c2, c3) -> np.ndarray:
    return np.stack([c0, c1, c1, c2, c2, c3, c3, c0], axis=1).reshape(-1, 3)


def _box_mesh(mn, mx, rgba, edge_rgba):
    """Lit triangles and edge lines for an axis-aligned box without a bottom face."""
    (x0, y0, z0), (x1, y1, z1) = mn, mx
    quads = [
        ((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1), (0, 0, 1)),
        ((x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1), (0, -1, 0)),
        ((x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1), (1, 0, 0)),
        ((x1, y1, z0), (x0, y1, z0), (x0, y1, z1), (x1, y1, z1), (0, 1, 0)),
        ((x0, y1, z0), (x0, y0, z0), (x0, y0, z1), (x0, y1, z1), (-1, 0, 0)),
    ]
    tris, lines = [], []
    for q in quads:
        corners = [np.array([c]) for c in q[:4]]
        tri = _quads_to_tris(*corners)
        tris.append(_mesh_verts(tri, np.tile(q[4], (len(tri), 1)), rgba))
        lines.append(_verts(_quads_to_lines(*corners), edge_rgba))
    return np.concatenate(tris), np.concatenate(lines)


def _capsule_template(sides: int = 12, rounds: int = 3) -> np.ndarray:
    """Unit capsule triangles as (direction x, y, z, end) vertices: two half spheres joined by a tube."""
    lat = np.concatenate([np.linspace(-math.pi / 2, 0, rounds + 1), np.linspace(0, math.pi / 2, rounds + 1)])
    end = np.repeat([0.0, 1.0], rounds + 1)
    lon = np.linspace(0, 2 * math.pi, sides + 1)
    grid = np.stack([np.outer(np.cos(lat), np.cos(lon)), np.outer(np.cos(lat), np.sin(lon)),
                     np.outer(np.sin(lat), np.ones(sides + 1)), np.outer(end, np.ones(sides + 1))], axis=2)
    a, b, c, d = grid[:-1, :-1], grid[:-1, 1:], grid[1:, 1:], grid[1:, :-1]
    return np.stack([a, b, c, a, c, d], axis=2).reshape(-1, 4).astype(np.float32)


class LidarGLView(LidarSceneMixin, QOpenGLWidget):
    """OpenGL 2.1 renderer: floor, dots, figures and the lit robot on the GPU;
    trails, rings and labels drawn on top with QPainter."""

    RENDERER = "opengl"
    gl_failed = pyqtSignal()

    def __init__(self, parent=None):
        QOpenGLWidget.__init__(self, parent)
        self._init_scene(MODEL_MAX_TRIANGLES_GL)
        self.gl = None
        self.line_program = None
        self.dot_program = None
        self.mesh_program = None
        self.capsule_program = None
        self.final_program = None
        self.vao = None
        self.vbo = None
        self.mesh_vbo = None
        self.capsule_vbo = None
        self.body_count = 0
        self.head_count = 0
        self.capsule_count = 0
        self.failed = False
        self.offscreen_ok = True
        self._offscreen = None
        self._pixel_scale = 1.0
        self._static = {}
        self._static_dirty = False
        self._scene_cache = (None, None)
        self._buffers: Dict[str, tuple] = {}
        self._cone_cache: tuple = (None, None, None)

    # ---------- setup ----------

    def _make_program(self, vertex: str, fragment: str, attributes) -> QOpenGLShaderProgram:
        program = QOpenGLShaderProgram(self)
        if not program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, vertex):
            raise RuntimeError("Vertex shader: " + program.log())
        if not program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, fragment):
            raise RuntimeError("Fragment shader: " + program.log())
        for loc, name in enumerate(attributes):
            program.bindAttributeLocation(name, loc)
        if not program.link():
            raise RuntimeError("Shader link: " + program.log())
        return program

    @staticmethod
    def _static_buffer(data: np.ndarray) -> QOpenGLBuffer:
        buf = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        buf.create()
        buf.setUsagePattern(QOpenGLBuffer.UsagePattern.StaticDraw)
        raw = np.ascontiguousarray(data, dtype=np.float32).tobytes()
        buf.bind()
        buf.allocate(raw, len(raw))
        buf.release()
        return buf

    def initializeGL(self):
        try:
            profile = QOpenGLVersionProfile()
            profile.setVersion(2, 1)
            self.gl = QOpenGLVersionFunctionsFactory.get(profile, self.context())
            if self.gl is None or not self.gl.initializeOpenGLFunctions():
                raise RuntimeError("OpenGL 2.1 functions unavailable")
            self.line_program = self._make_program(LINE_VERTEX_SHADER, LINE_FRAGMENT_SHADER, ("a_pos", "a_col"))
            self.dot_program = self._make_program(DOT_VERTEX_SHADER, DOT_FRAGMENT_SHADER,
                                                  ("a_pos", "a_col", "a_size", "a_seen"))
            self.mesh_program = self._make_program(MESH_VERTEX_SHADER, MESH_FRAGMENT_SHADER, ("a_pos", "a_nrm", "a_col"))
            self.capsule_program = self._make_program(CAPSULE_VERTEX_SHADER, MESH_FRAGMENT_SHADER, ("a_dir", "a_end"))
            self.vao = QOpenGLVertexArrayObject(self)
            if not self.vao.create():
                self.vao = None
            self.vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
            self.vbo.create()
            self.vbo.setUsagePattern(QOpenGLBuffer.UsagePattern.StreamDraw)
            capsule = _capsule_template()
            self.capsule_vbo, self.capsule_count = self._static_buffer(capsule), len(capsule)
            self._build_static()
            self.logger.info("Lidar view using OpenGL")
        except Exception as e:
            self.failed = True
            self.logger.warning(f"OpenGL lidar view unavailable, using QPainter: {e}")
            QTimer.singleShot(0, self.gl_failed.emit)
            return
        try:
            self.final_program = self._make_program(FINAL_VERTEX_SHADER, FINAL_FRAGMENT_SHADER, ("a_pos",))
        except Exception as e:
            self.offscreen_ok = False
            self.logger.warning(f"Lidar edge smoothing disabled: {e}")

    def _build_static(self):
        grid = np.arange(-GRID_HALF_M, GRID_HALF_M + 1, dtype=np.float64)
        a, b = np.meshgrid(grid, grid[:-1])
        z = np.full(a.shape, 0.001)
        lines = np.concatenate([np.stack([a, b, z, a, b + 1, z], axis=2).reshape(-1, 3),
                                np.stack([b, a, z, b + 1, a, z], axis=2).reshape(-1, 3)])
        g = PALETTE["grid"]
        fade = GRID_ALPHA * np.clip(1 - np.hypot(lines[:, 0], lines[:, 1]) / GRID_HALF_M, 0, 1)
        rgb = np.tile([g.redF(), g.greenF(), g.blueF()], (len(lines), 1))
        self._static["grid"] = _verts(lines, np.column_stack([rgb, fade]))

        dashes = []
        for r in RING_RADII_M:
            arc = self._ring_points(r)
            dashes += [arc[i:i + 2] for i in range(0, len(arc) - 1, 2)]
        self._static["rings"] = _verts(np.concatenate(dashes), (*(np.array(RING_COL) / 255.0), RING_ALPHA))

        ring = np.linspace(0, 2 * math.pi, 49)
        rim_pts = np.stack([np.cos(ring) * 0.9, np.sin(ring) * 0.9, np.full(49, 0.003)], axis=1)
        centre = np.zeros((48, 3)) + [0, 0, 0.003]
        shadow = np.stack([centre, rim_pts[:-1], rim_pts[1:]], axis=1).reshape(-1, 3)
        cols = np.tile(np.array([[0, 0, 0, 0.75], [0, 0, 0, 0], [0, 0, 0, 0]], dtype=np.float32), (48, 1))
        self._static["shadow"] = _verts(shadow, cols)

        rim = (*(np.array(PALETTE["accent"]) / 255.0), 0.9)
        body, edges, head = [], [], np.empty((0, 10), dtype=np.float32)
        if self.model is None:
            dark = (0.24, 0.24, 0.23, 1.0)
            for mn, mx, col in (((-0.42, -0.4, 0), (-0.24, 0.4, 0.3), dark), ((0.24, -0.4, 0), (0.42, 0.4, 0.3), dark),
                                ((-0.24, -0.32, 0.12), (0.24, 0.32, 0.62), (0.82, 0.6, 0.2, 1.0))):
                m, e = _box_mesh(mn, mx, col, rim)
                body.append(m)
                edges.append(e)
        else:
            v, f = self.model["vertices"], self.model["faces"]
            fn = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
            vn = np.zeros_like(v)
            for i in range(3):
                np.add.at(vn, f[:, i], fn)
            vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-9)
            rgba = np.concatenate([self.model["colours"], np.ones((len(f), 1))], axis=1)
            for part in (~self.head_faces, self.head_faces):
                pf = f[part]
                mesh = _mesh_verts(v[pf].reshape(-1, 3), vn[pf].reshape(-1, 3), np.repeat(rgba[part], 3, axis=0))
                if part is self.head_faces:
                    head = mesh
                else:
                    body.append(mesh)
        sp = self.sensor_pos
        m, e = _box_mesh((sp[0] - 0.05, sp[1] - 0.05, sp[2] - 0.06), (sp[0] + 0.05, sp[1] + 0.05, sp[2] + 0.06),
                         (0.08, 0.08, 0.09, 1.0), (95 / 255, 211 / 255, 1.0, 0.9))
        body.append(m)
        edges.append(e)
        body = np.concatenate(body)
        self._static["robot_edge"] = np.concatenate(edges)
        if self.mesh_vbo is not None:
            self.mesh_vbo.destroy()
        self.mesh_vbo = self._static_buffer(np.concatenate([body, head]))
        self.body_count, self.head_count = len(body), len(head)

        top, bottom = QColor(PALETTE["bg"][0]), QColor(PALETTE["bg"][1])
        b = [bottom.redF(), bottom.greenF(), bottom.blueF(), 1]
        t = [top.redF(), top.greenF(), top.blueF(), 1]
        self._static["background"] = _verts(SCREEN_QUAD, np.array([b, b, t, b, t, t]))

    def _sensor_moved(self):
        self._static_dirty = True

    def _cone_geometry(self):
        """Camera view cone on the floor, from the head and turned with the head pan."""
        key = round(self.head_pan_deg, 1)
        if self._cone_cache[0] == key:
            return self._cone_cache[1], self._cone_cache[2]
        pan = math.radians(self.head_pan_deg)
        cone_half = math.radians(CAMERA_HFOV_DEG / 2)
        ang = pan + np.linspace(-cone_half, cone_half, 25)
        hx, hy = HEAD_POS[0], HEAD_POS[1]
        near = np.stack([hx + np.sin(ang) * 0.4, hy + np.cos(ang) * 0.4, np.full(25, 0.0025)], axis=1)
        far = np.stack([hx + np.sin(ang) * CAMERA_CONE_LENGTH_M, hy + np.cos(ang) * CAMERA_CONE_LENGTH_M,
                        np.full(25, 0.0025)], axis=1)
        green = np.array(PALETTE["person"]) / 255.0
        tris = _quads_to_tris(near[:-1], far[:-1], far[1:], near[1:])
        alpha = np.tile([0.10, 0.0, 0.0, 0.10, 0.0, 0.10], 24)
        cone = _verts(tris, np.concatenate([np.tile(green, (len(tris), 1)), alpha[:, None]], axis=1))
        edge = _verts(np.array([near[0], far[0], near[-1], far[-1]]), (*green, 0.25))
        self._cone_cache = (key, cone, edge)
        return cone, edge

    # ---------- per-frame geometry ----------

    def _dot_geometry(self):
        """Room dots: room frame position, colour, real size and last-seen time (seconds since the view
        started). The shader places, sizes and fades them, so this only rebuilds when a scan arrives."""
        if not self.voxels:
            return None
        centres, cell = _dot_centres(self.voxels.keys)
        out = np.empty((len(centres), 8), dtype=np.float32)
        out[:, :3] = centres
        out[:, 3:6] = _dot_colour(centres[:, 2]) / 255.0
        out[:, 6] = cell * DOT_FILL
        out[:, 7] = self.voxels.times - self._start
        return out

    def _scene_geometry(self):
        """Room dots, rebuilt only when a scan arrives."""
        if self._scene_cache[0] != self.scan_version:
            self._scene_cache = (self.scan_version, self._dot_geometry())
        return self._scene_cache[1]

    def _strip_geometry(self):
        """Auto-brake strip outline: side lines that fade in toward the stopping line."""
        quads = self._strip_quads()
        if not quads:
            return None
        _, colour, alert = self._strip_state()
        full = STRIP_ALERT_ALPHA if alert else STRIP_ALPHA
        rgb = np.array(colour) / 255.0
        tris, cols = [], []
        for i, q in enumerate(quads):
            start = full if i == 2 else full * 0.3
            alpha = np.array([start, start, full, start, full, full])
            tris.append(q[[0, 1, 2, 0, 2, 3]])
            cols.append(np.column_stack([np.tile(rgb, (6, 1)), alpha]))
        return _verts(np.concatenate(tris), np.concatenate(cols))

    # ---------- matrices ----------

    def _matrices(self, cam):
        """Projection * view matrix, and the row that turns a robot frame position into distance along the view."""
        pos, fwd, right, up, _ = cam
        view = np.eye(4)
        view[0, :3], view[1, :3], view[2, :3] = right, up, -fwd
        view[:3, 3] = [-np.dot(right, pos), -np.dot(up, pos), np.dot(fwd, pos)]
        half = math.tan(math.radians(FIELD_OF_VIEW_DEG) / 2)
        aspect = max(1.0, self.width()) / max(1.0, self.height())
        near, far = 0.1, 100.0
        if self.preset == "top":
            half *= self.distance
            proj = np.array([[1 / (half * aspect), 0, 0, 0], [0, 1 / half, 0, 0],
                             [0, 0, -2 / (far - near), -(far + near) / (far - near)], [0, 0, 0, 1]])
        else:
            proj = np.array([[1 / (half * aspect), 0, 0, 0], [0, 1 / half, 0, 0],
                             [0, 0, (far + near) / (near - far), 2 * far * near / (near - far)], [0, 0, -1, 0]])
        return proj @ view, -view[2]

    def _room_matrix(self, offset=(0.0, 0.0)) -> np.ndarray:
        """Room frame, shifted by offset, to the drawn robot frame."""
        x, y, yaw = self.shown_pose
        c, s = math.cos(yaw), math.sin(yaw)
        dx, dy = offset[0] - x, offset[1] - y
        return np.array([[c, s, 0, c * dx + s * dy], [-s, c, 0, -s * dx + c * dy], [0, 0, 1, 0], [0, 0, 0, 1]])

    @staticmethod
    def _qmat(m: np.ndarray) -> QMatrix4x4:
        return QMatrix4x4(*[float(v) for v in m.flatten()])

    @staticmethod
    def _qvec(v) -> QVector3D:
        return QVector3D(float(v[0]), float(v[1]), float(v[2]))

    # ---------- drawing ----------

    def _attributes(self, program, layout, stride: int):
        for loc, offset, size in layout:
            program.setAttributeBuffer(loc, GL_FLOAT, offset, size, stride)
            program.enableAttributeArray(loc)

    def _release_attributes(self, program, count: int):
        for loc in range(count):
            program.disableAttributeArray(loc)

    def _buffer_for(self, key: Optional[str], data: np.ndarray):
        """Bound vertex buffer holding data. Keyed buffers only upload when the array object changes."""
        if key is None:
            raw = np.ascontiguousarray(data, dtype=np.float32).tobytes()
            self.vbo.bind()
            self.vbo.allocate(raw, len(raw))
            return self.vbo
        buf, held = self._buffers.get(key, (None, None))
        if buf is None:
            buf = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
            buf.create()
            buf.setUsagePattern(QOpenGLBuffer.UsagePattern.DynamicDraw)
        buf.bind()
        if held is not data:
            raw = np.ascontiguousarray(data, dtype=np.float32).tobytes()
            buf.allocate(raw, len(raw))
        self._buffers[key] = (buf, data)
        return buf

    def _draw(self, mode: int, data: Optional[np.ndarray], mvp: np.ndarray, key: Optional[str] = None):
        """Flat coloured triangles or lines."""
        if data is None or len(data) == 0:
            return
        p = self.line_program
        p.bind()
        p.setUniformValue("u_mvp", self._qmat(mvp))
        buf = self._buffer_for(key, data)
        self._attributes(p, ((0, 0, 3), (1, 12, 4)), VERTEX_STRIDE)
        self.gl.glDrawArrays(mode, 0, len(data))
        self._release_attributes(p, 2)
        buf.release()
        p.release()

    def _draw_dots(self, data: Optional[np.ndarray], mvp: np.ndarray, depth: np.ndarray, cam, now: float):
        if data is None or len(data) == 0:
            return
        p = self.dot_program
        p.bind()
        p.setUniformValue("u_mvp", self._qmat(mvp))
        p.setUniformValue("u_depth", QVector4D(*[float(v) for v in depth]))
        p.setUniformValue("u_fog", self._qvec(np.array(PALETTE["fog"]) / 255.0))
        p.setUniformValue("u_focal", float(cam[4] * self._pixel_scale))
        p.setUniformValue("u_max_size", float(self._dot_max_px() * self._pixel_scale))
        p.setUniformValue("u_now", float(now - self._start))
        p.setUniformValue("u_life", float(self.dot_life))
        p.setUniformValue("u_fade_from", float(DOT_FADE_FROM))
        p.setUniformValue("u_here", QVector2D(float(self.shown_pose[0]), float(self.shown_pose[1])))
        p.setUniformValue("u_dim", self._qvec(self._dot_fade()))
        p.setUniformValue("u_high", self._qvec(HEIGHT_LIMITS[self.preset]))
        buf = self._buffer_for("dots", data)
        self._attributes(p, ((0, 0, 3), (1, 12, 3), (2, 24, 1), (3, 28, 1)), DOT_STRIDE)
        self.gl.glDrawArrays(GL_POINTS, 0, len(data))
        self._release_attributes(p, 4)
        buf.release()
        p.release()

    def _light(self, program, eye, light, rim: float, spec: float):
        program.setUniformValue("u_light", self._qvec(light))
        program.setUniformValue("u_eye", self._qvec(eye))
        program.setUniformValue("u_rim", self._qvec(np.array(PALETTE["accent"]) / 255.0 * rim))
        program.setUniformValue("u_spec", float(spec))

    def _draw_robot(self, mvp: np.ndarray, depth: np.ndarray, cam):
        """Body, then the head turned about the neck with the real head's pan."""
        light = np.array([0.4, -0.6, 0.8]) / np.linalg.norm([0.4, -0.6, 0.8])
        pan = math.radians(self.head_pan_deg)
        c, s = math.cos(pan), math.sin(pan)
        nx, ny = MODEL_NECK_XY
        turn = np.array([[c, s, 0, nx - c * nx - s * ny], [-s, c, 0, ny + s * nx - c * ny], [0, 0, 1, 0], [0, 0, 0, 1]])
        back = np.linalg.inv(turn)
        p = self.mesh_program
        p.bind()
        self.mesh_vbo.bind()
        self._attributes(p, ((0, 0, 3), (1, 12, 3), (2, 24, 4)), MESH_STRIDE)
        for first, count, model, eye, sun in (
                (0, self.body_count, np.eye(4), cam[0], light),
                (self.body_count, self.head_count, turn, (back @ np.append(cam[0], 1.0))[:3], back[:3, :3] @ light)):
            if count:
                p.setUniformValue("u_mvp", self._qmat(mvp @ model))
                p.setUniformValue("u_depth", QVector4D(*[float(v) for v in depth @ model]))
                self._light(p, eye, sun, 1.0, 0.35)
                self.gl.glDrawArrays(GL_TRIANGLES, first, count)
        self._release_attributes(p, 3)
        self.mesh_vbo.release()
        p.release()

    def _draw_people(self, mvp: np.ndarray, depth: np.ndarray, cam):
        tracks = self.visible_tracks()
        if not tracks:
            return
        light = np.array([0.4, -0.6, 0.8]) / np.linalg.norm([0.4, -0.6, 0.8])
        p = self.capsule_program
        p.bind()
        p.setUniformValue("u_mvp", self._qmat(mvp))
        p.setUniformValue("u_depth", QVector4D(*[float(v) for v in depth]))
        self._light(p, cam[0], light, FIGURE_RIM, 0.09)
        self.capsule_vbo.bind()
        self._attributes(p, ((0, 0, 3), (1, 12, 1)), CAPSULE_STRIDE)
        for tr in tracks:
            colour = PALETTE["person"] if tr.camera_confirmed else PALETTE["unknown"]
            p.setUniformValue("u_col", self._qvec(np.array(colour) / 255.0 * 0.95))
            for a, b, radius in self._figure_parts(tr):
                p.setUniformValue("u_a", self._qvec(a))
                p.setUniformValue("u_b", self._qvec(b))
                p.setUniformValue("u_radius", float(radius))
                self.gl.glDrawArrays(GL_TRIANGLES, 0, self.capsule_count)
        self._release_attributes(p, 2)
        self.capsule_vbo.release()
        p.release()

    def _offscreen_target(self, w: int, h: int) -> Optional[QOpenGLFramebufferObject]:
        """Off-screen picture the scene is drawn into, or None to draw straight to the widget."""
        if not self.offscreen_ok:
            return None
        if self._offscreen is None or self._offscreen[0] != (w, h):
            fmt = QOpenGLFramebufferObjectFormat()
            fmt.setAttachment(QOpenGLFramebufferObject.Attachment.Depth)
            fmt.setInternalTextureFormat(GL_RGBA16F)
            self._offscreen = None
            target = QOpenGLFramebufferObject(w, h, fmt)
            if not target.isValid():
                self.offscreen_ok = False
                self.logger.warning("Lidar edge smoothing disabled: off-screen drawing isn't supported")
                return None
            self.gl.glBindTexture(GL_TEXTURE_2D, target.texture())
            self.gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            self.gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            self.gl.glBindTexture(GL_TEXTURE_2D, 0)
            self._offscreen = ((w, h), target)
        return self._offscreen[1]

    def _render_gl(self, cam, now: float):
        gl = self.gl
        if self._static_dirty:
            self._static_dirty = False
            self._build_static()
        dpr = self.devicePixelRatioF()
        w, h = int(self.width() * dpr), int(self.height() * dpr)
        zoom = SUPERSAMPLE if dpr < 1.5 else 1
        target = self._offscreen_target(w * zoom, h * zoom)
        if target is None:
            zoom = 1
        else:
            target.bind()
        self._pixel_scale = dpr * zoom

        t0 = time.perf_counter()
        dots = self._scene_geometry()
        self._timings["geometry"] = self._timings.get("geometry", 0.0) + (time.perf_counter() - t0)
        mvp, depth = self._matrices(cam)
        room = self._room_matrix()
        grid = self._room_matrix(np.round(self.shown_pose[:2]))
        show_robot = self.preset != "eye"

        if self.vao is not None:
            self.vao.bind()
        gl.glViewport(0, 0, w * zoom, h * zoom)
        gl.glColorMask(True, True, True, True)
        gl.glDepthMask(True)
        gl.glClearColor(0.0, 0.0, 0.0, 1.0)
        gl.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        gl.glEnable(GL_PROGRAM_POINT_SIZE)
        gl.glEnable(GL_POINT_SPRITE)
        gl.glDisable(GL_DEPTH_TEST)
        gl.glDisable(GL_BLEND)
        self._draw(GL_TRIANGLES, self._static["background"], np.eye(4), key="background")

        # Floor markings are see-through and leave alpha alone, as it holds distance rather than opacity
        gl.glColorMask(True, True, True, False)
        gl.glEnable(GL_BLEND)
        gl.glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        if show_robot:
            self._draw(GL_TRIANGLES, self._static["shadow"], mvp, key="shadow")
        cone, cone_edge = self._cone_geometry()
        self._draw(GL_TRIANGLES, cone, mvp, key="cone")
        self._draw(GL_LINES, cone_edge, mvp, key="cone_edge")
        self._draw(GL_LINES, self._static["grid"], mvp @ grid, key="grid")
        self._draw(GL_LINES, self._static["rings"], mvp, key="rings")
        self._draw(GL_TRIANGLES, self._strip_geometry(), mvp)
        gl.glDisable(GL_BLEND)

        gl.glColorMask(True, True, True, target is not None)
        gl.glEnable(GL_DEPTH_TEST)
        gl.glDepthFunc(GL_LEQUAL)
        if show_robot:
            self._draw_robot(mvp, depth, cam)
            self._draw(GL_LINES, self._static["robot_edge"], mvp, key="robot_edge")
        self._draw_people(mvp, depth, cam)
        self._draw_dots(dots, mvp @ room, depth @ room, cam, now)
        gl.glDisable(GL_DEPTH_TEST)
        gl.glColorMask(True, True, True, True)

        if target is not None:
            QOpenGLFramebufferObject.bindDefault()
            gl.glViewport(0, 0, w, h)
            self._draw_final(target, w, h)
        if self.vao is not None:
            self.vao.release()

    def _draw_final(self, target: QOpenGLFramebufferObject, w: int, h: int):
        """Scale the off-screen picture onto the widget with dark outlines where depth jumps."""
        gl = self.gl
        dpr = self.devicePixelRatioF()
        p = self.final_program
        p.bind()
        gl.glActiveTexture(GL_TEXTURE0)
        gl.glBindTexture(GL_TEXTURE_2D, target.texture())
        p.setUniformValue("u_tex", 0)
        p.setUniformValue("u_pixel", QVector2D(float(dpr / w), float(dpr / h)))
        p.setUniformValue("u_edges", 1.0 if DEPTH_EDGES else 0.0)
        buf = self._buffer_for("quad", SCREEN_QUAD)
        self._attributes(p, ((0, 0, 3),), 12)
        gl.glDrawArrays(GL_TRIANGLES, 0, 6)
        self._release_attributes(p, 1)
        buf.release()
        gl.glBindTexture(GL_TEXTURE_2D, 0)
        p.release()

    def paintGL(self):
        now = time.monotonic()
        dt = min(0.1, now - self._last_frame)
        self._last_frame = now
        self.frame_times.append(now)
        t_start = time.perf_counter()
        self.advance_tracks(now, dt)
        cam = self._camera()

        painter = QPainter(self)
        if not self.failed:
            painter.beginNativePainting()
            t0 = time.perf_counter()
            try:
                self._render_gl(cam, now)
            except Exception as e:
                self.failed = True
                self.logger.warning(f"OpenGL lidar view failed, using QPainter: {e}")
                QTimer.singleShot(0, self.gl_failed.emit)
            self._timings["gl"] = self._timings.get("gl", 0.0) + (time.perf_counter() - t0)
            painter.endNativePainting()

        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._timed("trails", self._draw_trails_and_rings, painter, cam, now)
        self._timed("beam", self._draw_focus_beam, painter, cam, now)
        self._timed("labels", self._draw_person_labels, painter, cam)
        self._timed("rings", self._draw_ring_labels, painter, cam)
        self._timed("strip", self._draw_strip_label, painter, cam)
        self._timed("overlay", self._draw_overlay, painter)
        painter.end()
        self._timings["total"] = self._timings.get("total", 0.0) + (time.perf_counter() - t_start)
        self._timed_frames += 1
        self._log_timings(now)


class LidarScreen(BaseScreen):
    """3D view of WALL-E's surroundings built from the Unitree L2 point cloud."""

    def _setup_screen(self):
        self.setStyleSheet("background: transparent;")
        self.camera_source = None
        self._attention = {"state": None, "focus_id": None, "time": 0.0}
        self.subscribe("attention_state", self._on_attention_state)
        self.subscribe("lidar_status", self._on_lidar_status)
        self.subscribe_while_visible("navigation", self._on_navigation)
        self.subscribe("lidar_level_result", self._on_level_result)
        self.subscribe("lidar_alert", self._on_lidar_alert)
        self.tracker = RoomTracker()
        self.movers = MoverFinder()
        self._live_frames: deque = deque(maxlen=LIVE_DETECT_FRAMES)
        self._last_live = 0.0
        self._lidar_status: Dict = {}
        self._streaming = False
        if self.websocket is not None:
            if hasattr(self.websocket, "register_binary_handler"):
                for magic in FRAME_MAGICS:
                    self.websocket.register_binary_handler(magic, self._on_lidar_frame)
            self.websocket.connected.connect(self._on_reconnected)
        self._parked_since = None
        self._brake = "off"
        self._brake_limiting = False
        self._last_status_request = 0.0
        self._scan_times: deque = deque(maxlen=20)

        self.card = QFrame()
        self.card.setObjectName(CARD_OBJECT_NAME)
        self.card.setFixedSize(CARD_WIDTH, CARD_HEIGHT)
        self.card.setStyleSheet(card_style())

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(CARD_PADDING, CARD_PADDING, CARD_PADDING, CARD_PADDING)
        card_layout.setSpacing(CARD_PADDING)
        self.card_layout = card_layout

        header = QHBoxLayout()
        header.setContentsMargins(4, 0, 0, 0)
        header.setSpacing(10)
        self.title_label = QLabel("SURROUNDINGS  ·  3D")
        self.title_label.setFont(px_font(14, bold=True, spacing=1.5))
        self.stats_label = QLabel("Lidar: waiting for backend")
        self.stats_label.setFont(px_font(13))
        self.stats_label.setTextFormat(Qt.TextFormat.RichText)
        self.stats_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.active_button = QPushButton("LIDAR: ON")
        self.active_button.setCheckable(True)
        self.active_button.setChecked(True)
        self.active_button.setFixedSize(110, 26)
        self.active_button.setFont(px_font(12, bold=True))
        self.active_button.clicked.connect(self._on_active_clicked)

        self.view_button = QPushButton("VIEW: CHASE")
        self.view_button.setFixedSize(110, 26)
        self.view_button.setFont(px_font(12, bold=True))

        self.level_button = QPushButton("CALIBRATE")
        self.level_button.setFixedSize(124, 26)
        self.level_button.setFont(px_font(12, bold=True))
        self.level_button.clicked.connect(self._on_level_clicked)
        self.level_confirm_timer = QTimer(self)
        self.level_confirm_timer.setSingleShot(True)
        self.level_confirm_timer.setInterval(LEVEL_CONFIRM_MS)
        self.level_confirm_timer.timeout.connect(self._show_level_button)

        self.reset_button = QPushButton("RESET VIEW")
        self.reset_button.setFixedSize(110, 26)
        self.reset_button.setFont(px_font(12, bold=True))

        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(self.stats_label)
        header.addWidget(self.view_button)
        header.addWidget(self.reset_button)
        self.header_divider = QFrame()
        self.header_divider.setFixedSize(1, 22)
        self.header_divider.setStyleSheet("background: #666; border: none;")
        header.addWidget(self.header_divider)
        header.addWidget(self.active_button)
        header.addWidget(self.level_button)
        self.view = self._make_view()
        self.reset_button.clicked.connect(lambda: self.view.reset_view())
        self.view_button.clicked.connect(lambda: self._next_view(1))
        card_layout.addWidget(self.view, 1)

        self.header_widget = QWidget(self.card)
        self.header_widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.header_widget.setStyleSheet("background: transparent;")
        self.header_widget.setLayout(header)
        self.header_widget.setGeometry(CARD_PADDING + HEADER_INSET, CARD_PADDING + HEADER_INSET,
                                       CARD_WIDTH - 2 * (CARD_PADDING + HEADER_INSET), HEADER_HEIGHT)
        self.header_widget.raise_()

        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(105, 27, 12, 6)
        main_layout.addWidget(self.card, 0, Qt.AlignmentFlag.AlignTop)
        main_layout.addStretch()

        self.frame_timer = QTimer(self)
        self.frame_timer.timeout.connect(self._tick)

        self._apply_styles()
        theme_manager.register_callback(self._apply_styles)

    def set_camera_source(self, camera_screen):
        """Camera screen whose tracked people give the bearing of WALL-E's attention focus."""
        self.camera_source = camera_screen

    def _on_attention_state(self, message: Dict):
        self._attention = {"state": message.get("state"), "focus_id": message.get("focus_id"),
                           "time": time.monotonic()}

    def _next_view(self, step: int = 1):
        self.view_button.setText(f"VIEW: {self.view.next_view(step).upper()}")

    def _on_navigation(self, msg: Dict):
        """D-pad: left/right change view, up/down zoom, select resets the view."""
        action = msg.get("action")
        if action == "left":
            self._next_view(-1)
        elif action == "right":
            self._next_view(1)
        elif action == "up":
            self.view.zoom(DPAD_ZOOM_STEP)
        elif action == "down":
            self.view.zoom(1.0 / DPAD_ZOOM_STEP)
        elif action == "select":
            self.view.reset_view()

    def _focus_track(self, now: float) -> Optional[int]:
        """Lidar track WALL-E is paying attention to, matched by bearing from the camera."""
        tracks = {t.id: t for t in self.view.visible_tracks(now)}
        if not tracks:
            return None
        att = self._attention
        state = (att["state"] or "").upper()
        if att["focus_id"] is None or state in ("", "OFF") or now - att["time"] > ATTENTION_TIMEOUT_S:
            return None
        cam = self.camera_source
        people = getattr(cam, "_last_people", None) if cam is not None else None
        person = next((p for p in (people or []) if p.get("id") == att["focus_id"]), None)
        if person is None:
            return None
        bearing = math.radians(self.view.head_pan_deg + (person["cx"] - 0.5) * CAMERA_HFOV_DEG)
        best, best_diff = None, math.radians(ATTENTION_MATCH_DEG)
        for t in tracks.values():
            diff = abs(math.atan2(t.centre[0] - HEAD_POS[0], t.centre[1] - HEAD_POS[1]) - bearing)
            if diff < best_diff:
                best, best_diff = t.id, diff
        return best

    def _make_view(self):
        if USE_OPENGL:
            view = LidarGLView()
            view.gl_failed.connect(self._fall_back_to_painter)
            return view
        return LidarView()

    def _fall_back_to_painter(self):
        """Swap the OpenGL view for the QPainter one, keeping scans, tracks and camera."""
        old = self.view
        if isinstance(old, LidarView):
            return
        new = LidarView()
        for attr in ("has_scan", "voxels", "tracks", "_next_track", "last_scan_time", "preset", "target",
                     "yaw_offset", "pitch", "distance", "_yaw", "focus_track", "ceiling", "nearest_object",
                     "empty_message", "scan_version", "sensor_pos", "head_pan_deg", "head_tilt",
                     "_head_glide", "notice", "dot_life", "auto_fit", "_fit_scale", "_fade_goal",
                     "_fade_far", "pose", "shown_pose", "_lead", "pose_speed", "brake", "strip"):
            setattr(new, attr, getattr(old, attr))
        self.card_layout.replaceWidget(old, new)
        old.hide()
        old.deleteLater()
        self.view = new
        self.header_widget.raise_()

    def _apply_styles(self, *_):
        primary = theme_manager.get("primary_color")
        self.card.setStyleSheet(card_style())
        self.title_label.setStyleSheet(f"color: {primary}; border: none; background: transparent;")
        self.stats_label.setStyleSheet("color: #9e9e9e; border: none; background: transparent;")
        self.active_button.setStyleSheet(button_style(checked_fill=primary))
        self.reset_button.setStyleSheet(button_style())
        self._show_level_button()
        self.view_button.setStyleSheet(button_style())

    # ---------- live lidar ----------

    def _set_stream(self, enable: bool, force: bool = False):
        """Ask the backend to start or stop the binary point stream for this Deck."""
        if enable == self._streaming and not force:
            return
        if self.websocket is None or not self.websocket.is_connected():
            self._streaming = False
            return
        if self.send_websocket_message("lidar_stream", enable=enable):
            self._streaming = enable

    def _on_reconnected(self):
        self._streaming = False
        self._set_stream(self.isVisible(), force=True)

    def _show_level_button(self):
        """Draw the calibrate button, in amber while it waits for the confirming tap."""
        waiting = self.level_confirm_timer.isActive()
        self.level_button.setText("TAP TO CONFIRM" if waiting else "CALIBRATE")
        self.level_button.setStyleSheet(button_style() + (LEVEL_CONFIRM_STYLE if waiting else ""))

    def _on_level_clicked(self):
        """Calibrating replaces the saved lidar mount angle, so it takes a second tap to confirm."""
        if self.level_confirm_timer.isActive():
            self.level_confirm_timer.stop()
            self._level_floor()
        else:
            self.level_confirm_timer.start()
        self._show_level_button()

    def _level_floor(self):
        """Ask the backend to measure the mount tilt and height from the floor and save them."""
        if self.send_websocket_message("lidar_level_floor"):
            self.level_button.setEnabled(False)
            self.view.show_notice("CALIBRATING - KEEP THE FLOOR AHEAD CLEAR", PALETTE["accent"])
            QTimer.singleShot(5000, lambda: self.level_button.setEnabled(True))

    def _on_level_result(self, message: Dict):
        self.level_button.setEnabled(True)
        if message.get("ok"):
            self.view.show_notice(f"FLOOR CALIBRATED  ·  {message.get('corrected_deg', 0):.1f}° CORRECTED  ·  "
                                  f"HEIGHT {message.get('height_m', 0):.2f} m", PALETTE["person"])
        else:
            self.view.show_notice(f"NOT CALIBRATED: {message.get('error', 'unknown error')}".upper(), PALETTE["unknown"])

    def _on_lidar_alert(self, message: Dict):
        if message.get("kind") == "tilt":
            level = message.get("level")
            if level == "ok":
                self.view.show_notice("BODY LEVEL AGAIN", PALETTE["person"])
            else:
                colour = DANGER_COL if level == "failsafe" else PALETTE["unknown"]
                suffix = "  ·  FAILSAFE" if level == "failsafe" else ""
                self.view.show_notice(f"TILTED {message.get('tilt_deg', 0):.0f}°{suffix}", colour)
        elif message.get("kind") == "bump":
            self.view.show_notice(f"BUMP  ·  {message.get('jolt_g', 0):.1f} g", PALETTE["unknown"])
        elif message.get("kind") == "brake":
            self.view.show_notice(f"AUTO-BRAKE  ·  OBSTACLE {message.get('clearance_m', 0):.1f} m AHEAD", DANGER_COL)

    def _on_active_clicked(self, checked: bool):
        """Lidar on/off switch: the backend applies and saves it, then sends back the new status."""
        self._show_active(checked)
        if not self.send_websocket_message("lidar_set_active", active=checked):
            self._show_active(self._lidar_status.get("active", True))

    def _show_active(self, active: bool):
        self.active_button.blockSignals(True)
        self.active_button.setChecked(bool(active))
        self.active_button.blockSignals(False)
        self.active_button.setText("LIDAR: ON" if active else "LIDAR: OFF")

    def _on_lidar_status(self, message: Dict):
        self._lidar_status = message
        self._show_active(message.get("active", True))
        mount = message.get("mount") or {}
        if mount.get("position_m"):
            self.view.set_sensor_pos(mount["position_m"])
        self.view.strip = message.get("brake_strip")
        if time.monotonic() - self._last_live > LIVE_TIMEOUT_S:
            self._show_lidar_status()

    def _show_lidar_status(self):
        st = self._lidar_status
        if not st:
            self.stats_label.setText("Lidar: waiting for backend")
        elif not st.get("enabled", True):
            self.stats_label.setText("Lidar disabled in backend config")
        elif not st.get("active", True):
            self.stats_label.setText("Lidar off")
        elif st.get("connected"):
            self.stats_label.setText(f"Lidar {st.get('lidar_ip', '')}  ·  {st.get('points_per_s', 0):,} pts/s")
        else:
            self.stats_label.setText("Lidar not connected")

    def _follow_motion(self, points: np.ndarray, yaw: Optional[float], now: float):
        """Work out how far WALL-E has moved since the last frame and shift what moves with him.
        The room dots are remembered in room coordinates, so they stay where they are."""
        people = [t.centre for t in self.view.visible_tracks(now)]
        old = self.tracker.pose
        pose = self.tracker.update(points, yaw, self._settled(now), now, people)
        if self.tracker.restarted:
            self._live_frames.clear()
            self.movers.reset()
        elif not np.array_equal(old, pose):
            for i, frame in enumerate(self._live_frames):
                self._live_frames[i] = to_robot(to_room(frame, old), pose).astype(np.float32)
        self.view.move_to(pose, self.tracker.speed, self.tracker.restarted)

    def _poll_lidar_status(self, now: float):
        """Refresh the lidar status every couple of seconds while no live data is arriving."""
        if now - self._last_status_request < STATUS_POLL_S:
            return
        self._last_status_request = now
        if self.websocket is not None and self.websocket.is_connected():
            self.send_websocket_message("get_lidar_status")

    def _empty_message(self):
        """Headline and hint for the empty view, from the backend and lidar status."""
        if self.websocket is None or not self.websocket.is_connected():
            return ("BACKEND DISCONNECTED", "The view returns when the robot reconnects")
        st = self._lidar_status
        if not st:
            return ("WAITING FOR LIDAR STATUS", "Asking the backend about the lidar")
        if not st.get("enabled", True):
            return ("LIDAR DISABLED", "Enable the lidar in the backend hardware config")
        if not st.get("active", True):
            return ("LIDAR OFF", "The lidar won't spin and auto-braking is off until it's switched on")
        if st.get("connected"):
            return ("WAITING FOR LIDAR DATA", "The lidar is connected and the first scan should appear shortly")
        return ("NO LIDAR CONNECTED", "Check the L2's power and Ethernet cable")

    def _camera_bearings(self) -> Optional[List[float]]:
        cam = self.camera_source
        if cam is None or not getattr(cam, "tracking_enabled", False):
            return None
        if time.monotonic() - getattr(cam, "_last_people_time", 0.0) > CAMERA_PEOPLE_MAX_AGE_S:
            return None
        pan = self.view.head_pan_deg
        return [pan + (p["cx"] - 0.5) * CAMERA_HFOV_DEG for p in (getattr(cam, "_last_people", None) or []) if "cx" in p]

    def _on_lidar_frame(self, data: bytes):
        if not self.isVisible():
            return
        try:
            decoded = decode_frame(data)
        except Exception as e:
            self.logger.warning(f"Bad lidar frame: {e}")
            return
        if decoded is None:
            return
        _, _, points, extras = decoded
        now = time.monotonic()
        if "head" in extras:
            self.view.set_head(*extras["head"], now)
        self._note_parked(extras.get("parked", False), now)
        self._follow_motion(points, extras.get("yaw"), now)
        self._update_dot_life(now)
        self._brake = extras["brake_gap"] if "brake_gap" in extras else "off"
        self._brake_limiting = bool(extras.get("brake_limiting"))
        self.view.brake = {"gap": extras["brake_gap"], "limiting": self._brake_limiting,
                           "holding": bool(extras.get("brake_holding")),
                           "speed": extras.get("speed")} if "brake_gap" in extras else None
        self._last_live = now
        self._live_frames.append(points)
        self.view.set_scan(points, self._find_people(points, now))
        self._scan_times.append(now)
        self._update_stats(len(points), self.view.tracked_count())

    def _find_people(self, points: np.ndarray, now: float) -> List[Dict]:
        """People in this scan: whatever moves against the background, plus person shapes standing clear."""
        limit = self.view.ceiling.limit
        bearings, origin = self._camera_bearings(), (float(HEAD_POS[0]), float(HEAD_POS[1]))
        tracked = [t.detection for t in self.view.visible_tracks(now) if not t.idle(now)]
        found = self.movers.update(points, self.view.pose, self.view.sensor_pos, limit, now, tracked)
        for det in found:
            det["label"] = camera_label(det["centre"], bearings, origin=origin)
        for det in detect_people(np.concatenate(self._live_frames), bearings, origin=origin, max_z=limit):
            if det["label"] == "PERSON" and all(
                    math.dist(det["centre"], other["centre"]) > SAME_PERSON_M for other in found):
                found.append(det)
        return found

    def _tick(self):
        now = time.monotonic()
        if self._last_live and now - self._last_live > LIVE_TIMEOUT_S:
            self._last_live = 0.0
            self._brake = "off"
            self._live_frames.clear()
            self._scan_times.clear()
            self.tracker.reset()
            self.movers.reset()
            self.view.clear()
            self._show_lidar_status()
        if not self._last_live:
            self._poll_lidar_status(now)
            self.view.empty_message = self._empty_message()
        self.view.set_focus(self._focus_track(now))
        self.view.update()

    def _note_parked(self, parked: bool, now: float):
        if not parked:
            self._parked_since = None
        elif self._parked_since is None:
            self._parked_since = now

    def _settled(self, now: float) -> bool:
        """WALL-E has been still long enough to have rolled to a stop."""
        return self._parked_since is not None and now - self._parked_since >= PARKED_SETTLE_S

    def _update_dot_life(self, now: float):
        """Keep room dots while WALL-E's position is known, so the L2's shifting scan pattern fills the
        room in. If it isn't, only hold them for long while he's still."""
        if self.tracker.locked:
            life = ROOM_LIFETIME_S
        else:
            life = PARKED_LIFETIME_S if self._settled(now) else VOXEL_LIFETIME_S
        self.view.set_dot_life(life, now)

    def _update_stats(self, n_points: int, n_people: int):
        closest = self._closest_text()
        self.stats_label.setText(f"{n_people} tracked  ·  {closest}{self.view.fps():.0f} fps")

    @staticmethod
    def _brake_span(text: str, colour) -> str:
        """Brake value coloured by what auto-brake is doing: red stopped, amber slowing, green full speed."""
        r, g, b = (int(c) for c in colour[:3])
        return f'<span style="color: rgb({r}, {g}, {b}); font-weight: 600;">{text}</span>'

    def _closest_text(self) -> str:
        """The auto-brake gap while auto-braking is watching (0 = forward drive stopped), otherwise the
        closest object or person measured from WALL-E's centre like the figure labels."""
        if self._brake != "off":
            if self._brake is None:
                return f"brake: {self._brake_span('path clear', PALETTE['person'])}  ·  "
            if self._brake <= 0.0:
                colour = DANGER_COL
            elif self._brake_limiting:
                colour = PALETTE["unknown"]
            else:
                colour = PALETTE["person"]
            return f"brake: {self._brake_span(f'{self._brake:.2f} m', colour)}  ·  "
        obj, person = self.view.nearest_object, self.view.nearest_person()
        if person is not None and (obj is None or person <= obj):
            return f"closest: person {person:.1f} m  ·  "
        if obj is not None:
            return f"closest: object {obj:.1f} m  ·  "
        return ""

    def showEvent(self, event):
        super().showEvent(event)
        self.frame_timer.start(FRAME_INTERVAL_MS)
        self._show_lidar_status()
        self._set_stream(True)

    def hideEvent(self, event):
        self.frame_timer.stop()
        self.level_confirm_timer.stop()
        self._show_level_button()
        self._set_stream(False)
        super().hideEvent(event)

    def cleanup(self):
        self.frame_timer.stop()
        self._set_stream(False)
        if self.websocket is not None and hasattr(self.websocket, "unregister_binary_handler"):
            for magic in FRAME_MAGICS:
                self.websocket.unregister_binary_handler(magic, self._on_lidar_frame)
        try:
            theme_manager.unregister_callback(self._apply_styles)
        except Exception:
            pass
