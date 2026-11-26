"""Stage 1: multi-zone hazard detection, speed estimation, and PPE checks.

Pipeline per frame: YOLO detection -> ByteTrack -> per-track zone/speed/PPE
rule evaluation -> annotated frame + list of alert events.
"""
from __future__ import annotations

import logging
import threading
import time
import warnings
from collections import defaultdict, deque
from dataclasses import dataclass, field
from math import hypot
from typing import Deque, Dict, List, Optional, Tuple

import cv2
import numpy as np
import supervision as sv
from sqlalchemy.orm import Session
from ultralytics import YOLO

from . import config_loader
from .config import EngineConfig, Zone

logger = logging.getLogger(__name__)

TrackHistory = Deque[Tuple[float, float, float]]  # (x, y, timestamp)

# Class ids from the forklift model are offset by this much before being
# merged with the main detector's detections, so e.g. forklift class id 0
# doesn't collide with the main detector's class id 0 ("person" in COCO).
FORKLIFT_CLASS_ID_OFFSET = 1000

# A track not seen for this long is considered gone; its history is evicted
# on the next prune pass rather than kept forever (ByteTrack ids only ever
# increase, so an unbounded dict would otherwise leak for the life of the
# worker thread).
STALE_TRACK_TIMEOUT_S = 30.0
PRUNE_INTERVAL_FRAMES = 100

ALERT_COLORS = {
    "exclusion": (0, 0, 255),
    "speeding": (0, 128, 255),
    "missing_ppe": (0, 200, 255),
    "separation_breach": (255, 0, 255),
    "failed_to_stop": (0, 255, 255),
}

# Speed below which a "vehicle"-kind track counts as stopped for stop-sign
# compliance. Never exactly 0 -- tracking/detection-box jitter on a
# genuinely-stationary vehicle still produces a small nonzero displacement
# over the speed window -- so this is a tolerance, not a literal threshold.
STOP_MAX_SPEED_KMH = 2.0
# Stop-required zones: a vehicle counts as stopped once its ground point stays
# within this distance of one spot for the zone's stop_min_seconds. Position-
# based rather than "speed under STOP_MAX_SPEED_KMH on every frame", where one
# jittery box reset the timer and parked cars got "failed_to_stop".
STOP_MAX_DRIFT_M = 0.5
# Speed is only reported once a track's samples span this fraction of
# speed_window_s (and there are at least SPEED_MIN_SAMPLES of them) -- a
# brand-new track's first frames are mostly box jitter. 3, not more: a
# vehicle only the forklift model sees gets a fresh sample every
# heavy_model_interval_frames (reused boxes are skipped, see process_frame).
SPEED_MIN_SPAN_FRACTION = 0.7
SPEED_MIN_SAMPLES = 3
# Upper bound on samples kept per track (old ones are trimmed by time anyway).
TRACK_HISTORY_MAXLEN = 64

# PPE colour fallback (`_hivis_pixel_counts`): a person passes if at least
# EngineConfig.hivis_min_pixels of their crop are hi-vis coloured, judged per
# hue band with a per-band saturation floor (EngineConfig.hivis_*_min_saturation,
# tunable on the Detection Settings page). Hue edges and brightness floors are
# fixed: common light skin sits at hue 16-18, so the yellow band must start
# above it (22) or bare arms/faces would pass.
HIVIS_LIME_HUE = (22, 62)  # 62 stops short of pure green (~65+)
HIVIS_PURPLE_HUE = (125, 180)
HIVIS_LIME_MIN_VALUE = 60
HIVIS_WARM_MIN_VALUE = 120
# Bright red = fluoro orange through the magenta-cast cameras (measured: hue
# 1-2, S ~130, V ~210); faces/skin in site crops never reached this.
HIVIS_RED_HUE = (5, 170)  # hue <= 5 or >= 170
HIVIS_RED_MIN_SATURATION = 120
HIVIS_RED_MIN_VALUE = 190

# Shadow filter (`_filter_person_shadows`): a "person" box touching another
# person is that person's shadow if almost nothing in it differs from the
# floor around it, or a darkened copy of that floor. Measured on site: shadow
# box 2% "other" pixels, real person 22% (skin, hair, clothes, vest).
SHADOW_RING_FRACTION = 0.25  # floor sample ring, as a fraction of the box's width/height
SHADOW_HUE_TOLERANCE = 12  # OpenCV hue units (0-180)
SHADOW_GREY_MAX_SATURATION = 40  # below this a floor's hue is just noise
SHADOW_DARKEN_RANGE = (0.3, 0.85)  # shadow brightness / floor; darker is hair or black clothing
SHADOW_FLOOR_RANGE = (0.85, 1.15)
SHADOW_MAX_OTHER_FRACTION = 0.08
SHADOW_MIN_SHADOW_FRACTION = 0.15
SHADOW_TOUCH_MARGIN = 0.1  # boxes this fraction of their height apart still "touch"

# Reflective-stripe check (`_reflective_stripe_pixels`): a dark jacket with
# white reflective tape counts as hi-vis. Measured on 4 site crops: tape
# covers 6-14% of the torso band; a white shirt 0%, floor beside a dark
# figure ~4% (floor-coloured pixels are excluded on top of that).
STRIPE_BAND_ROWS = (0.15, 0.65)  # torso: below the head, above the legs
STRIPE_BAND_COLS = (0.15, 0.85)  # body, not the floor at the box's sides
STRIPE_MAX_SATURATION = 70  # tape is colourless (white/silver)
STRIPE_MIN_VALUE = 150
STRIPE_MIN_CONTRAST = 60  # brightness above the torso's median

# Obstruction check (`_is_floor_line_obstructed`, opt-in): items covering the
# floor line between a person and a vehicle. Floor-like = the floor's colour
# at 30-140% of its brightness (shadows and lighting gradients still count
# as floor); an unbroken non-floor run this long means something's there.
OBSTRUCTION_FLOOR_PATCH = (6, 6)  # half-width, height (px) of the floor sample below each ground point
OBSTRUCTION_FLOOR_RATIO = (0.3, 1.4)
OBSTRUCTION_MIN_RUN_PX = 8
OBSTRUCTION_MIN_RUN_FRACTION = 0.25  # of the sampled line


def _compare_to_floor(hsv: np.ndarray, floor: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """(mask of pixels the floor's colour, brightness / floor brightness) for
    int16 HSV pixels against a floor's median HSV. On a grey floor
    (saturation below SHADOW_GREY_MAX_SATURATION) hue is noise, so "same
    colour" just means grey too."""
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    floor_h, floor_s, floor_v = (float(c) for c in floor)
    if floor_s < SHADOW_GREY_MAX_SATURATION:
        same_colour = s < SHADOW_GREY_MAX_SATURATION
    else:
        dh = np.abs(h - floor_h)
        same_colour = np.minimum(dh, 180 - dh) <= SHADOW_HUE_TOLERANCE
    return same_colour, v / max(floor_v, 1.0)


def _segment_crosses_polygon(a: Tuple[float, float], b: Tuple[float, float], poly: np.ndarray) -> bool:
    """True if the segment a-b passes through the polygon with neither end
    inside it -- the two ends are on opposite sides of it. An end inside
    (a person standing in the racking zone) isn't separated by it."""
    if cv2.pointPolygonTest(poly, a, False) >= 0 or cv2.pointPolygonTest(poly, b, False) >= 0:
        return False
    n = max(2, int(hypot(b[0] - a[0], b[1] - a[1]) / 2))  # sample every ~2 px
    return any(
        cv2.pointPolygonTest(
            poly, (a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n), False
        ) >= 0
        for i in range(1, n)
    )

# Every camera runs its own VisionEngine (own tracker/history/zones), but
# cameras sharing a model path (the common case -- everyone uses the same
# yolov8s.pt/ppe_model.pt) must NOT each load their own copy of the weights:
# with N cameras that's N copies of the same file resident on the GPU for no
# benefit. Cache loaded models by path and hand out the shared instance.
#
# YOLO.predict() is not safe to call concurrently on the same instance (it
# mutates an internal predictor object), so each cached model gets its own
# lock that every caller must hold for the duration of a predict() call.
_model_cache: Dict[str, YOLO] = {}
_model_cache_lock = threading.Lock()
_model_predict_locks: Dict[str, threading.Lock] = {}


def _get_shared_model(path: str) -> Tuple[YOLO, threading.Lock]:
    with _model_cache_lock:
        model = _model_cache.get(path)
        if model is None:
            model = YOLO(path)
            _model_cache[path] = model
            _model_predict_locks[path] = threading.Lock()
        return model, _model_predict_locks[path]


@dataclass
class _TrackInfo:
    track_id: int
    xyxy: np.ndarray
    class_name: str
    kind: str
    point: Tuple[float, float]
    speed_kmh: Optional[float]
    history: TrackHistory
    zone_hits: List[str] = field(default_factory=list)
    alerts: List[str] = field(default_factory=list)


class VisionEngine:
    def __init__(self, config: EngineConfig):
        self.config = config

        self.detector, self._detector_lock = _get_shared_model(config.detector_model_path)
        self.detector_names = self.detector.model.names
        self.class_names: Dict[int, str] = dict(self.detector_names)

        self.ppe_model: Optional[YOLO] = None
        self.ppe_names: Dict[int, str] = {}
        self._ppe_lock: Optional[threading.Lock] = None
        if config.ppe_model_path:
            try:
                self.ppe_model, self._ppe_lock = _get_shared_model(config.ppe_model_path)
                self.ppe_names = self.ppe_model.model.names
            except Exception:  # pragma: no cover - depends on external file
                logger.exception(
                    "Could not load PPE model at '%s'. Falling back to "
                    "colour-heuristic PPE check.", config.ppe_model_path,
                )
                self.ppe_model = None
                self._ppe_lock = None

        self.forklift_model: Optional[YOLO] = None
        self.forklift_names: Dict[int, str] = {}
        self._forklift_lock: Optional[threading.Lock] = None
        if config.forklift_model_path:
            try:
                self.forklift_model, self._forklift_lock = _get_shared_model(
                    config.forklift_model_path
                )
                self.forklift_names = self.forklift_model.model.names
                self.class_names.update({
                    class_id + FORKLIFT_CLASS_ID_OFFSET: name
                    for class_id, name in self.forklift_names.items()
                })
            except Exception:  # pragma: no cover - depends on external file
                logger.exception(
                    "Could not load forklift model at '%s'. Forklifts will "
                    "only be picked up if the main detector mislabels them "
                    "as a COCO vehicle class.", config.forklift_model_path,
                )
                self.forklift_model = None
                self._forklift_lock = None

        with warnings.catch_warnings():
            # supervision 0.30 flags ByteTrack as deprecated (removal in 0.31)
            # with no replacement class shipped yet; revisit when it lands.
            warnings.simplefilter("ignore", FutureWarning)
            # ByteTrack only spawns a *new* track for a detection scoring at
            # least `det_thresh`, which it sets to
            # track_activation_threshold + 0.1 (0.35 with the sv default of
            # 0.25) -- regardless of the confidence floor already applied by
            # the detector's own `conf=` filter. With detection_conf=0.2,
            # any person detected at 0.2-0.35 confidence (common for
            # distant/partially-occluded people) passed the detector but was
            # then silently dropped every frame since it could never become
            # a track, and `process_frame` skips untracked detections
            # entirely. Lowering track_activation_threshold so det_thresh
            # lands at the detector's own conf floor means anything the
            # detector reports is actually eligible to be tracked.
            self.tracker = sv.ByteTrack(
                track_activation_threshold=max(0.05, config.detection_conf - 0.1),
                # Default is 30 frames -- only ~1.7s at our ~18fps -- after
                # which a briefly-occluded person (behind a forklift, in
                # shadow) comes back under a new id and gets a duplicate
                # event. Hold lost tracks ~5s instead.
                lost_track_buffer=90,
            )

        self.zone_polygons: Dict[str, np.ndarray] = {
            zone.id: np.array(zone.polygon, dtype=np.int32) for zone in config.zones
        }
        # Populated by _recompute_restriction() below whenever
        # config.restrict_to_zone_id names a currently-loaded zone: the crop
        # offset/size (in full-frame coordinates) used to mask+crop just the
        # detector's input -- detections are shifted back to full-frame
        # coordinates immediately after, so zone polygons/drawing/output
        # never need a separate crop-space version (see process_frame).
        self._restrict_offset: Optional[Tuple[int, int]] = None
        self._restricted_frame_size: Optional[Tuple[int, int]] = None
        self._recompute_restriction()

        self.track_history: Dict[int, TrackHistory] = defaultdict(
            lambda: deque(maxlen=TRACK_HISTORY_MAXLEN)
        )
        self._track_last_seen: Dict[int, float] = {}
        self._frames_since_prune = 0
        # Snapshot of the current frame's tracks (kind/class_name/point),
        # for camera_manager to read after process_frame() returns -- used
        # to accumulate the Usage Heatmap's position counts without vision_engine
        # itself needing any DB access.
        self.last_tracks: List[_TrackInfo] = []

        # Frame counter driving the heavy-model throttle (forklift/PPE
        # run every `heavy_model_interval_frames`-th frame; the main detector
        # + tracker still run every frame so tracking stays smooth). Detections
        # from the last run are cached and reused on the frames in between,
        # rather than dropped, so a forklift doesn't flicker out of its
        # track between heavy-model frames.
        self._frame_index = 0
        self._cached_forklift_detections: Optional[sv.Detections] = None
        # track_id -> (is_ppe_ok, frame_index last checked, failed checks so far)
        self._ppe_cache: Dict[int, Tuple[bool, int, int]] = {}
        # track_id -> hi-vis pixel counts from its last colour check, stored
        # on missing_ppe events so the Coaching Workbench can show why it failed
        self._hivis_counts: Dict[int, Dict[str, int]] = {}
        # track_id -> (origin_x, origin_y, first_seen_ts, max_displacement_m)
        # for the static-structure check below (first two fields fixed at
        # first sighting; max_displacement_m grows monotonically).
        self._vehicle_static_check: Dict[int, Tuple[float, float, float, float]] = {}
        # track_id -> zone_id -> {"anchor": (x, y)|None, "anchor_since": ts,
        # "satisfied": bool, "frames": int} for stop-required zones (see
        # _apply_rules) -- whether this track ever stayed within
        # STOP_MAX_DRIFT_M of one spot for `stop_min_seconds` while inside
        # that zone, checked at the moment it leaves.
        self._stop_progress: Dict[int, Dict[str, dict]] = {}
        # track_id -> zone ids it was inside as of the previous frame, so a
        # zone-exit (present last frame, absent this frame) can be detected --
        # zone_hits itself is a fully memoryless per-frame recomputation.
        self._track_last_zone_hits: Dict[int, List[str]] = {}

    # ------------------------------------------------------------------ utils

    def _class_name(self, class_id: int) -> str:
        return self.class_names.get(class_id, str(class_id))

    def _object_kind(self, class_name: str) -> str:
        if class_name == "person":
            return "person"
        if class_name in self.config.vehicle_class_names:
            return "vehicle"
        return "other"

    @staticmethod
    def _ground_point(xyxy: np.ndarray) -> Tuple[float, float]:
        x1, y1, x2, y2 = xyxy
        return float((x1 + x2) / 2), float(y2)

    def _speed_kmh(self, history: TrackHistory) -> Optional[float]:
        """Theil-Sen velocity (median of the velocities between every pair of
        samples) over the last speed_window_s of ground points, in metres via
        the calibration. A median, not a least-squares fit: when the box jumps
        (switching between the main and forklift detector's differently-sized
        boxes, or catching up after a reused one) only a few pairs are off,
        so the jump doesn't drag the speed up. Live data: a forklift reading
        ~4 km/h peaked at 6.9 with the old fit, 4.4 with this + 1.5 s window."""
        if len(history) < SPEED_MIN_SAMPLES:
            return None
        if history[-1][2] - history[0][2] < SPEED_MIN_SPAN_FRACTION * self.config.speed_window_s:
            return None
        t = np.array([h[2] for h in history])
        g = np.array(self.config.calibration.ground_points([(h[0], h[1]) for h in history]))
        i, j = np.triu_indices(len(t), k=1)
        dt = t[j] - t[i]
        ok = dt > 1e-6
        v = (g[j][ok] - g[i][ok]) / dt[ok][:, None]  # metres per second, per pair
        if not len(v):
            return None
        vx, vy = np.median(v, axis=0)
        return float(hypot(vx, vy)) * 3.6

    def _is_static_structure(self, track_id: int, xyxy: np.ndarray, ts: float) -> bool:
        """True once a "vehicle"-kind track is confirmed to be a static
        structure (e.g. a shipping container or trailer body) rather than a
        real vehicle -- its box has kept overlapping the box it was first
        seen with for at least static_vehicle_confirm_s. Real vehicles
        almost always move away at some point; a permanent structure never
        does, which is the only signal available to tell them apart from a
        large flat-sided "car"/"truck"-shaped object alone.

        Uses box overlap in pixel space rather than calibrated real-world
        displacement: the detector often flips its class guess for the same
        static object between "car" and "truck" frame to frame, drawing a
        differently-sized box each time, which a calibrated-distance check
        of the ground point would misread as movement."""
        origin = self._vehicle_static_check.get(track_id)
        if origin is None:
            self._vehicle_static_check[track_id] = (xyxy.copy(), ts)
            return False
        origin_xyxy, first_ts = origin
        x1 = max(xyxy[0], origin_xyxy[0])
        y1 = max(xyxy[1], origin_xyxy[1])
        x2 = min(xyxy[2], origin_xyxy[2])
        y2 = min(xyxy[3], origin_xyxy[3])
        inter_area = max(0.0, x2 - x1) * max(0.0, y2 - y1)
        area = max(xyxy[2] - xyxy[0], 0) * max(xyxy[3] - xyxy[1], 0)
        origin_area = (
            max(origin_xyxy[2] - origin_xyxy[0], 0) * max(origin_xyxy[3] - origin_xyxy[1], 0)
        )
        smaller_area = min(area, origin_area)
        overlap = inter_area / smaller_area if smaller_area > 0 else 0.0
        if overlap < self.config.static_vehicle_min_overlap:
            # Moved away from where it started -- real motion, not a static
            # object with a jittery class label. Restart the confirmation
            # window from here rather than from the original sighting.
            self._vehicle_static_check[track_id] = (xyxy.copy(), ts)
            return False
        return ts - first_ts >= self.config.static_vehicle_confirm_s

    def _prune_stale_tracks(self, now: float) -> None:
        """Evicts history for tracks not seen in a while. ByteTrack ids only
        ever increase for the life of a worker, so without this,
        track_history/_track_last_seen would grow forever."""
        stale_ids = [
            track_id for track_id, last_seen in self._track_last_seen.items()
            if now - last_seen > STALE_TRACK_TIMEOUT_S
        ]
        for track_id in stale_ids:
            self.track_history.pop(track_id, None)
            self._track_last_seen.pop(track_id, None)
            self._ppe_cache.pop(track_id, None)
            self._hivis_counts.pop(track_id, None)
            self._vehicle_static_check.pop(track_id, None)
            self._stop_progress.pop(track_id, None)
            self._track_last_zone_hits.pop(track_id, None)

    def _check_ppe(self, track_id: int, frame: np.ndarray, xyxy: np.ndarray) -> bool:
        """Returns True if required PPE (hi-vis vest) is detected/present.
        Throttled per-track like the forklift model (a vest doesn't come
        on or off between consecutive frames), reusing the last result for
        `heavy_model_interval_frames` frames instead of re-running the model.

        Only reports missing PPE once `ppe_min_failed_checks` separate checks
        in a row have failed: a single check is easily fooled (a new track's
        badly fitted box, motion blur, the vest turned away), and one failed
        check is reused for several frames -- enough on its own to pass
        incident confirmation."""
        cached = self._ppe_cache.get(track_id)
        if cached is not None and cached[0]:
            # Once a track has been seen in hi-vis it stays compliant: a vest
            # doesn't come off mid-walk, but a later check can easily miss it
            # (shade, turning away, partly behind a forklift) and would
            # otherwise raise a false missing-PPE alert.
            return True
        if not self._is_full_body_visible(xyxy):
            # Only part of the person (typically just the legs) is in view,
            # so "no vest in the crop" says nothing. Not cached, so they're
            # judged as soon as they're fully in view.
            return True
        min_fails = self.config.ppe_min_failed_checks
        if cached is not None and self._frame_index - cached[1] < self.config.heavy_model_interval_frames:
            return cached[2] < min_fails
        result = self._check_ppe_uncached(frame, xyxy, track_id)
        fails = 0 if result else (cached[2] if cached is not None else 0) + 1
        self._ppe_cache[track_id] = (result, self._frame_index, fails)
        return result or fails < min_fails

    def _is_driver_of(self, person_xyxy: np.ndarray, vehicle_xyxy: np.ndarray) -> bool:
        """True if the person's box sits (almost) entirely inside the
        vehicle's box -- i.e. they're the driver/operator in the cab, not a
        pedestrian near it. Measured as intersection over the *person's* area
        (containment), so the much larger vehicle box doesn't dilute it."""
        px1, py1, px2, py2 = (float(v) for v in person_xyxy)
        person_area = max(px2 - px1, 0.0) * max(py2 - py1, 0.0)
        if person_area <= 0:
            return False
        ix = max(0.0, min(px2, float(vehicle_xyxy[2])) - max(px1, float(vehicle_xyxy[0])))
        iy = max(0.0, min(py2, float(vehicle_xyxy[3])) - max(py1, float(vehicle_xyxy[1])))
        return (ix * iy) / person_area >= self.config.driver_containment_threshold

    def _is_full_body_visible(self, xyxy: np.ndarray) -> bool:
        """False if the person's box is cut off at the TOP -- by the frame's
        top edge, or (with a zone-only view) by the top of the zone polygon,
        where everything above was masked out before detection -- so only the
        legs are in view and "no vest" can't be judged. A box cut off at the
        bottom or sides still shows the torso (where the vest is), so that
        person is still checked."""
        margin = self.config.ppe_full_body_margin_px
        if margin < 0:
            return True
        x1, y1, x2, _ = (float(v) for v in xyxy)
        if y1 <= margin:
            return False
        if self._restrict_offset is not None:
            poly = self.zone_polygons[self.config.restrict_to_zone_id]
            # Signed distance of the box's top-centre (the head) from the
            # polygon edge: a box truncated by the mask has its top sitting
            # right on the boundary.
            dist = cv2.pointPolygonTest(poly, ((x1 + x2) / 2, y1), True)
            if dist < margin:
                return False
        return True

    def _check_ppe_uncached(
        self, frame: np.ndarray, xyxy: np.ndarray, track_id: Optional[int] = None
    ) -> bool:
        x1, y1, x2, y2 = (int(v) for v in xyxy)
        x1, y1 = max(x1, 0), max(y1, 0)
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            return True  # can't evaluate; don't false-alarm on a degenerate crop

        if self.ppe_model is not None:
            with self._ppe_lock:
                results = self.ppe_model.predict(crop, verbose=False)[0]
            detected_classes = {
                self.ppe_names.get(int(c), "") for c in results.boxes.cls
            }
            positive_terms = ("vest", "hi-vis", "hivis", "high-vis", "safety-vest")
            negative_terms = ("no-vest", "no_vest", "novest")
            if any(t in name.lower() for name in detected_classes for t in negative_terms):
                return False
            if any(t in name.lower() for name in detected_classes for t in positive_terms):
                return True
            # The model found no vest. On a typical elevated CCTV view a person
            # is only ~20-60px tall, far smaller than the close-up images the
            # PPE model was trained on, so it routinely detects nothing at all
            # even on someone in obvious hi-vis. "No vest found" is therefore
            # not evidence of "no vest" -- let the colour check decide instead
            # of flagging every distant worker as missing PPE.

        counts = self._hivis_pixel_counts(frame, xyxy)
        passed = sum(counts.values()) >= self.config.hivis_min_pixels
        if self.config.accept_reflective_stripes:
            counts["stripe"], counts["stripe_needed"] = self._reflective_stripe_pixels(frame, xyxy)
            passed = passed or counts["stripe"] >= counts["stripe_needed"]
        if track_id is not None:
            self._hivis_counts[track_id] = counts
        return passed

    def _reflective_stripe_pixels(self, frame: np.ndarray, xyxy: np.ndarray) -> Tuple[int, int]:
        """(stripe pixels, stripe pixels needed to pass) for a dark jacket with
        reflective tape: colourless pixels in the torso band that are bright
        and much brighter than the person's own torso. A white shirt is bright
        all over, so it has no such contrast; floor-coloured pixels (bright
        floor beside someone in dark clothes) are left out."""
        sample = self._sample_box_and_floor(frame, xyxy, [])
        if sample is None:
            return 0, 1
        box, same_colour, ratio = sample
        h, w = box.shape[:2]
        rows = slice(int(h * STRIPE_BAND_ROWS[0]), int(h * STRIPE_BAND_ROWS[1]))
        cols = slice(int(w * STRIPE_BAND_COLS[0]), int(w * STRIPE_BAND_COLS[1]))
        band = box[rows, cols]
        if band.size == 0:
            return 0, 1
        s, v = band[..., 1], band[..., 2]
        median_v = np.median(v)
        floor = (same_colour & (ratio >= SHADOW_FLOOR_RANGE[0]) & (ratio <= SHADOW_FLOOR_RANGE[1]))[rows, cols]
        stripe = (
            (s < STRIPE_MAX_SATURATION) & (v >= STRIPE_MIN_VALUE)
            & (v >= median_v + STRIPE_MIN_CONTRAST) & ~floor
        )
        # Bright background beside the person (white racking/shelving) has dark
        # torso on only ONE side in its row; tape on the jacket has torso on both
        # sides, or spans the whole row (neither). Drop the one-sided pixels so
        # shelving can't pass someone with no vest.
        dark = v < median_v + STRIPE_MIN_CONTRAST / 2
        dark_left = np.logical_or.accumulate(dark, axis=1)
        dark_right = np.logical_or.accumulate(dark[:, ::-1], axis=1)[:, ::-1]
        stripe &= dark_left == dark_right
        needed = max(self.config.hivis_min_pixels, int(np.ceil(self.config.stripe_min_fraction * s.size)))
        return int(np.count_nonzero(stripe)), needed

    def _heuristic_hivis_check(self, crop: np.ndarray) -> bool:
        box = np.array([0, 0, crop.shape[1], crop.shape[0]])
        return sum(self._hivis_pixel_counts(crop, box).values()) >= self.config.hivis_min_pixels

    def _hivis_pixel_counts(self, frame: np.ndarray, xyxy: np.ndarray) -> Dict[str, int]:
        """Fallback colour check. Site rule: a small patch of yellow, orange or
        purple in the crop counts as hi-vis (the warehouse cameras' magenta
        cast renders fluoro orange as pink/red/purple, so those count too).

        On OpenCV's 0-180 hue scale that's three bands (non-overlapping, so
        the counts add up), each with its own saturation floor:
        - yellow/lime (HIVIS_LIME_HUE): the site's fluoro lime vests, which
          peak at hue ~25-54 and are often pale in shade -- low floor;
        - orange/red (0-21) and purple/pink (HIVIS_PURPLE_HUE): skin, faces,
          arms and brown shoes sit here too (S ~60-130), so only
          fluoro-strength saturation counts by default -- otherwise anyone
          with a visible face passes.

        Also counted as orange: bright red (HIVIS_RED_*) -- on the magenta-cast
        cameras fluoro orange reads hue ~0-2 at S ~130, far below the orange
        floor, but faces/skin are never that bright and red at once.

        The whole box counts: the site has no yellow floor lines, so nothing
        needs excluding. shortcut: a yellow-cast camera whose whole floor is
        in the yellow band passes everyone; that needs the camera's white
        balance fixed."""
        frame_h, frame_w = frame.shape[:2]
        x1, y1, x2, y2 = (int(round(v)) for v in xyxy)
        x1, y1, x2, y2 = max(x1, 0), max(y1, 0), min(x2, frame_w), min(y2, frame_h)
        if x2 <= x1 or y2 <= y1:
            return {"yellow": 0, "orange": 0, "purple": 0}
        hsv = cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
        lime_lo, lime_hi = HIVIS_LIME_HUE
        purple_lo, purple_hi = HIVIS_PURPLE_HUE
        cfg = self.config
        bands = {
            "yellow": (lime_lo, lime_hi, cfg.hivis_yellow_min_saturation, HIVIS_LIME_MIN_VALUE),
            "orange": (0, lime_lo - 1, cfg.hivis_orange_min_saturation, HIVIS_WARM_MIN_VALUE),
            "purple": (purple_lo, purple_hi, cfg.hivis_purple_min_saturation, HIVIS_WARM_MIN_VALUE),
        }
        masks = {
            name: cv2.inRange(hsv, (lo, s, v), (hi, 255, 255)) > 0
            for name, (lo, hi, s, v) in bands.items()
        }
        h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        red = (
            ((h <= HIVIS_RED_HUE[0]) | (h >= HIVIS_RED_HUE[1]))
            & (s >= HIVIS_RED_MIN_SATURATION) & (v >= HIVIS_RED_MIN_VALUE)
        )
        masks["orange"] |= red & ~masks["purple"]  # keep the bands non-overlapping
        return {name: int(np.count_nonzero(m)) for name, m in masks.items()}

    # -------------------------------------------------------------- DB config

    def refresh_from_db(self, db: Session) -> None:
        """Reloads zones + active calibration from the DB without reloading
        the (expensive) detector/PPE models or resetting active tracks."""
        if self.config.camera_id is None:
            raise ValueError("refresh_from_db requires EngineConfig.camera_id to be set")
        self.config.zones = config_loader.load_zones_from_db(db, camera_id=self.config.camera_id)
        self.config.calibration = config_loader.load_calibration_from_db(
            db, camera_id=self.config.camera_id, default=self.config.calibration
        )
        self.zone_polygons = {
            zone.id: np.array(zone.polygon, dtype=np.int32) for zone in self.config.zones
        }
        self._recompute_restriction()

    def _recompute_restriction(self) -> None:
        """(Re)derives the zone-only-view crop from config.restrict_to_zone_id
        + the current zone_polygons. Called on load and whenever zones are
        reloaded, since either the target zone's shape or its very existence
        (deleted -> falls back to full-frame) can change."""
        zone_id = self.config.restrict_to_zone_id
        poly = self.zone_polygons.get(zone_id) if zone_id is not None else None
        if poly is None:
            self._restrict_offset = None
            self._restricted_frame_size = None
            return
        frame_w, frame_h = self.config.frame_size
        x, y, w, h = cv2.boundingRect(poly)
        x, y = max(x, 0), max(y, 0)
        w, h = min(w, frame_w - x), min(h, frame_h - y)
        self._restrict_offset = (x, y)
        self._restricted_frame_size = (w, h)

    @property
    def output_frame_size(self) -> Tuple[int, int]:
        """The actual (w, h) of the frame process_frame() returns. Always
        config.frame_size: even with restrict_to_zone_id active, only the
        detector's input is cropped -- the returned/streamed frame is the
        full camera view, with detections shifted back to full-frame
        coordinates (see process_frame), so callers no longer need to treat
        a restricted camera's output size any differently."""
        return self.config.frame_size

    # --------------------------------------------------------------- drawing

    def draw_zones(self, frame: np.ndarray) -> None:
        """Draws every zone (fill, outline, name) onto `frame` in place."""
        self._draw_zones(frame, self.zone_polygons)

    def _draw_zones(self, frame: np.ndarray, zone_polygons: Dict[str, np.ndarray]) -> None:
        for zone in self.config.zones:
            poly = zone_polygons.get(zone.id)
            if poly is None or len(poly) == 0:
                continue  # fully outside the zone-only-view crop
            overlay = frame.copy()
            cv2.fillPoly(overlay, [poly], zone.color_bgr)
            cv2.addWeighted(overlay, 0.15, frame, 0.85, 0, dst=frame)
            cv2.polylines(frame, [poly], True, zone.color_bgr, 2)
            label_pos = tuple(poly[0])
            cv2.putText(
                frame, zone.name, label_pos, cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                zone.color_bgr, 1, cv2.LINE_AA,
            )

    def _draw_track(
        self, frame: np.ndarray, xyxy: np.ndarray, label: str,
        speed_kmh: Optional[float], color: Tuple[int, int, int],
        history: TrackHistory,
    ) -> None:
        x1, y1, x2, y2 = (int(v) for v in xyxy)
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
        text = label if speed_kmh is None else f"{label} {speed_kmh:.1f}km/h"
        cv2.putText(
            frame, text, (x1, max(y1 - 8, 0)), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
            color, 1, cv2.LINE_AA,
        )
        if len(history) >= 2:
            x0, y0, _ = history[0]
            x1v, y1v, _ = history[-1]
            cv2.arrowedLine(
                frame, (int(x0), int(y0)), (int(x1v), int(y1v)), color, 2,
                tipLength=0.35,
            )

    @staticmethod
    def _draw_separation_line(
        frame: np.ndarray, p1: Tuple[float, float], p2: Tuple[float, float], distance_m: float
    ) -> None:
        pt1, pt2 = (int(p1[0]), int(p1[1])), (int(p2[0]), int(p2[1]))
        cv2.line(frame, pt1, pt2, ALERT_COLORS["separation_breach"], 2)
        mid = ((pt1[0] + pt2[0]) // 2, (pt1[1] + pt2[1]) // 2)
        cv2.putText(
            frame, f"{distance_m:.1f}m", mid, cv2.FONT_HERSHEY_SIMPLEX, 0.5,
            ALERT_COLORS["separation_breach"], 1, cv2.LINE_AA,
        )

    @staticmethod
    def _draw_alert_banner(frame: np.ndarray, messages: List[str]) -> None:
        if not messages:
            return
        h, w = frame.shape[:2]
        banner_h = 22 * len(messages) + 10
        overlay = frame.copy()
        cv2.rectangle(overlay, (0, 0), (w, banner_h), (0, 0, 0), -1)
        cv2.addWeighted(overlay, 0.5, frame, 0.5, 0, dst=frame)
        for i, msg in enumerate(messages):
            cv2.putText(
                frame, msg, (10, 20 + i * 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                (0, 0, 255), 1, cv2.LINE_AA,
            )

    @staticmethod
    def _suppress_contained_boxes(
        detections: sv.Detections, threshold: float
    ) -> sv.Detections:
        """Removes the lower-confidence box of any pair whose overlap area
        covers at least `threshold` of the *smaller* box's area. Catches
        same-object duplicates that plain IoU-based NMS misses because the
        two boxes are very different sizes -- e.g. a forklift model boxing
        just the body in one detection and the body-plus-raised-mast in
        another, which overlap heavily but score a low IoU (IoU divides by
        the *union*, which is dominated by the larger box)."""
        n = len(detections)
        if n < 2:
            return detections
        xyxy = detections.xyxy
        confidence = detections.confidence if detections.confidence is not None else np.zeros(n)
        x1, y1, x2, y2 = xyxy[:, 0], xyxy[:, 1], xyxy[:, 2], xyxy[:, 3]
        areas = np.maximum(x2 - x1, 0) * np.maximum(y2 - y1, 0)

        order = np.argsort(-confidence)  # highest confidence first
        keep = np.ones(n, dtype=bool)
        for i_idx in range(n):
            i = order[i_idx]
            if not keep[i]:
                continue
            for j_idx in range(i_idx + 1, n):
                j = order[j_idx]
                if not keep[j]:
                    continue
                inter_w = max(0.0, min(x2[i], x2[j]) - max(x1[i], x1[j]))
                inter_h = max(0.0, min(y2[i], y2[j]) - max(y1[i], y1[j]))
                inter_area = inter_w * inter_h
                smaller_area = min(areas[i], areas[j])
                if smaller_area > 0 and inter_area / smaller_area >= threshold:
                    keep[j] = False  # j has the lower (or equal) confidence
        return detections[keep]

    def _filter_implausible_person_boxes(self, detections: sv.Detections) -> sv.Detections:
        """Drops "person" detections whose box isn't tall enough to
        plausibly be a standing/crouching person -- catches e.g. a pair of
        wheelie bins viewed from an elevated angle, which forms a roughly
        square silhouette the generic COCO detector sometimes misclassifies
        as "person". Never touches non-person boxes."""
        if len(detections) == 0 or self.config.person_min_aspect_ratio <= 0:
            return detections
        person_class_ids = {cid for cid, name in self.class_names.items() if name == "person"}
        if not person_class_ids:
            return detections
        is_person = np.array([int(c) in person_class_ids for c in detections.class_id])
        if not is_person.any():
            return detections
        xyxy = detections.xyxy
        widths = np.maximum(xyxy[:, 2] - xyxy[:, 0], 1e-6)
        heights = np.maximum(xyxy[:, 3] - xyxy[:, 1], 1e-6)
        aspect_ratios = heights / widths
        keep = ~is_person | (aspect_ratios >= self.config.person_min_aspect_ratio)
        return detections[keep]

    def _filter_person_shadows(self, detections: sv.Detections, frame: np.ndarray) -> sv.Detections:
        """Drops "person" boxes that are really the shadow of a person next
        to them. A shadow is attached at the feet, so only a box touching
        another person box is a candidate, and it's only dropped if that
        neighbour isn't shadow-like itself -- a lone worker in dark clothes,
        or two people side by side, are always kept."""
        if not self.config.ignore_person_shadows or len(detections) < 2:
            return detections
        person_idx = [
            i for i, c in enumerate(detections.class_id) if self._class_name(int(c)) == "person"
        ]
        if len(person_idx) < 2:
            return detections
        boxes = detections.xyxy
        neighbours: Dict[int, List[int]] = {}
        for i in person_idx:
            x1, y1, x2, y2 = boxes[i]
            m = SHADOW_TOUCH_MARGIN * (y2 - y1)
            neighbours[i] = [
                j for j in person_idx if j != i
                and boxes[j][0] <= x2 + m and boxes[j][2] >= x1 - m
                and boxes[j][1] <= y2 + m and boxes[j][3] >= y1 - m
            ]
        others = {i: [boxes[j] for j in person_idx if j != i] for i in person_idx}
        shadow_like = {
            i: self._is_shadow_like(frame, boxes[i], others[i])
            for i in person_idx if neighbours[i]
        }
        keep = np.ones(len(detections), dtype=bool)
        for i, is_shadow in shadow_like.items():
            if is_shadow and any(not shadow_like.get(j, False) for j in neighbours[i]):
                keep[i] = False
        return detections[keep]

    @staticmethod
    def _is_shadow_like(frame: np.ndarray, xyxy: np.ndarray, other_boxes: List[np.ndarray]) -> bool:
        """True if the box holds only floor (same hue and brightness as the
        ring of floor just outside it) and darkened floor (same hue, 30-85%
        as bright), with a real share of the latter."""
        sample = VisionEngine._sample_box_and_floor(frame, xyxy, other_boxes)
        if sample is None:
            return False
        _, same_colour, ratio = sample
        shadow = same_colour & (ratio >= SHADOW_DARKEN_RANGE[0]) & (ratio < SHADOW_DARKEN_RANGE[1])
        floor = same_colour & (ratio >= SHADOW_FLOOR_RANGE[0]) & (ratio <= SHADOW_FLOOR_RANGE[1])
        other = ~(shadow | floor)
        return bool(
            other.mean() < SHADOW_MAX_OTHER_FRACTION and shadow.mean() >= SHADOW_MIN_SHADOW_FRACTION
        )

    @staticmethod
    def _sample_box_and_floor(
        frame: np.ndarray, xyxy: np.ndarray, other_boxes: List[np.ndarray]
    ) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray]]:
        """Compares a box's pixels with the floor in a ring just outside it
        (other person boxes left out). Returns (box HSV as int16, mask of
        pixels the floor's colour, brightness / floor brightness), or None
        if too little floor is visible to judge."""
        frame_h, frame_w = frame.shape[:2]
        x1, y1, x2, y2 = (int(round(v)) for v in xyxy)
        x1, y1, x2, y2 = max(x1, 0), max(y1, 0), min(x2, frame_w), min(y2, frame_h)
        if x2 - x1 < 2 or y2 - y1 < 2:
            return None
        dx = max(1, int((x2 - x1) * SHADOW_RING_FRACTION))
        dy = max(1, int((y2 - y1) * SHADOW_RING_FRACTION))
        rx1, ry1 = max(x1 - dx, 0), max(y1 - dy, 0)
        rx2, ry2 = min(x2 + dx, frame_w), min(y2 + dy, frame_h)
        hsv = cv2.cvtColor(frame[ry1:ry2, rx1:rx2], cv2.COLOR_BGR2HSV).astype(np.int16)

        # Floor sample: the ring around the box, minus any other person.
        ring = np.ones(hsv.shape[:2], dtype=bool)
        for bx1, by1, bx2, by2 in [(x1, y1, x2, y2), *other_boxes]:
            ring[
                max(int(by1) - ry1, 0):max(int(by2) - ry1, 0),
                max(int(bx1) - rx1, 0):max(int(bx2) - rx1, 0),
            ] = False
        if np.count_nonzero(ring) < 20:
            return None
        box = hsv[y1 - ry1:y2 - ry1, x1 - rx1:x2 - rx1]
        same_colour, ratio = _compare_to_floor(box, np.median(hsv[ring], axis=0))
        return box, same_colour, ratio

    def _filter_by_class_confidence(self, detections: sv.Detections) -> sv.Detections:
        """Applies independent confidence floors per class on top of the
        single floor the main detector was actually run at (detection_conf,
        set to the minimum of these so nothing needed here got dropped
        early) -- lets e.g. "truck" be tightened without also raising the
        floor for "person". bus/motorcycle share car_confidence (not
        separately exposed). Classes with no configured threshold (anything
        besides person/car/truck/bus/motorcycle) pass through untouched."""
        if len(detections) == 0 or detections.confidence is None:
            return detections
        thresholds = {
            "person": self.config.person_confidence,
            "car": self.config.car_confidence,
            "truck": self.config.truck_confidence,
            "bus": self.config.car_confidence,
            "motorcycle": self.config.car_confidence,
        }
        keep = np.array([
            detections.confidence[i] >= thresholds.get(self._class_name(int(c)), 0.0)
            for i, c in enumerate(detections.class_id)
        ])
        return detections[keep]

    def _overlaps_any(self, box: np.ndarray, others: np.ndarray) -> bool:
        """True if `box` duplicates any of `others` by the same tests the
        vehicle dedup uses: IoU, or intersection over the smaller box's area
        (so a COCO "truck" boxing a forklift plus its load, or a tug plus its
        trailer, counts as the same vehicle)."""
        iw = np.clip(np.minimum(box[2], others[:, 2]) - np.maximum(box[0], others[:, 0]), 0, None)
        ih = np.clip(np.minimum(box[3], others[:, 3]) - np.maximum(box[1], others[:, 1]), 0, None)
        inter = iw * ih
        area = (box[2] - box[0]) * (box[3] - box[1])
        areas = (others[:, 2] - others[:, 0]) * (others[:, 3] - others[:, 1])
        iou = inter / np.maximum(area + areas - inter, 1e-9)
        contained = inter / np.maximum(np.minimum(area, areas), 1e-9)
        return bool(
            (iou >= self.config.vehicle_nms_iou_threshold).any()
            or (contained >= self.config.vehicle_containment_threshold).any()
        )

    def _dedup_vehicle_detections(self, detections: sv.Detections) -> sv.Detections:
        """Suppresses duplicate boxes on the same vehicle -- e.g. the main
        detector calling a forklift "truck" while the forklift model also
        boxes it, or either model emitting two overlapping boxes for one
        vehicle at a low detection_conf. Restricted to "vehicle"-kind boxes
        only (never touches/competes against "person" boxes), so a person
        legitimately overlapping a vehicle -- e.g. riding on the forks --
        is never suppressed by this."""
        if len(detections) == 0:
            return detections
        is_vehicle = np.array([
            self._object_kind(self._class_name(int(c))) == "vehicle"
            for c in detections.class_id
        ])
        if not is_vehicle.any():
            return detections
        # The forklift/tug model is the specialist: where it boxes the same
        # vehicle the COCO detector calls "truck"/"car"/"bus", its label wins
        # regardless of confidence (COCO has no forklift class, so its
        # front-view forklift "truck" often outscores the forklift model's box).
        # Trade-off: a real truck whose box mostly encloses a forklift (e.g.
        # being loaded) is dropped too -- the forklift box still covers that spot.
        custom = is_vehicle & (detections.class_id >= FORKLIFT_CLASS_ID_OFFSET)
        if custom.any():
            custom_boxes = detections.xyxy[custom]
            duplicate = np.array([
                is_vehicle[i] and not custom[i] and self._overlaps_any(detections.xyxy[i], custom_boxes)
                for i in range(len(detections))
            ])
            detections, is_vehicle = detections[~duplicate], is_vehicle[~duplicate]
        vehicles = detections[is_vehicle].with_nms(
            threshold=self.config.vehicle_nms_iou_threshold, class_agnostic=True
        )
        vehicles = self._suppress_contained_boxes(
            vehicles, self.config.vehicle_containment_threshold
        )
        others = detections[~is_vehicle]
        if len(others) == 0:
            return vehicles
        return sv.Detections.merge([others, vehicles])

    @staticmethod
    def _rescale_detections(detections: sv.Detections, scale: float) -> sv.Detections:
        """Maps detection boxes from downscaled-frame pixel space back up to
        full frame_size space (a no-op at scale == 1.0)."""
        if scale != 1.0 and len(detections) > 0:
            detections.xyxy = detections.xyxy / scale
        return detections

    # -------------------------------------------------------------- pipeline

    def process_frame(
        self, frame: np.ndarray, ts: Optional[float] = None
    ) -> Tuple[np.ndarray, List[dict]]:
        """`ts` = when the frame was captured (camera_manager passes its
        arrival time); defaults to now."""
        ts = time.time() if ts is None else ts
        frame = cv2.resize(frame, self.config.frame_size, interpolation=cv2.INTER_AREA)
        annotated = frame.copy()

        if self._restrict_offset is not None:
            # Zone-only *detection*: black out everything outside the target
            # zone's polygon, then crop to its bounding box, so nothing
            # outside it ever reaches the detector -- but `annotated` (what
            # gets streamed/snapshotted) stays the full, uncropped frame, so
            # the user can still see the whole camera view live; only the
            # area outside the zone never gets boxes/alerts drawn on it,
            # since nothing was ever detected there. Detections coming back
            # from `detect_frame` are in that crop's coordinate space, so
            # they're shifted back to full-frame coordinates below (right
            # after the main+forklift detections are merged/deduped) --
            # from that point on, tracking/zones/drawing all operate in the
            # same full-frame space as an unrestricted camera, no separate
            # "restricted zone polygons" needed.
            mask = np.zeros(frame.shape[:2], dtype=np.uint8)
            cv2.fillPoly(mask, [self.zone_polygons[self.config.restrict_to_zone_id]], 255)
            masked = cv2.bitwise_and(frame, frame, mask=mask)
            x, y = self._restrict_offset
            w, h = self._restricted_frame_size
            detect_frame = masked[y:y + h, x:x + w]
        else:
            detect_frame = frame

        # detection_downscale only shrinks the input to the forklift
        # model below. The main detector -- the only source of "person"
        # detections -- always gets the full frame_size frame: shrinking it
        # too (as before) made distant/small people fall below what
        # YOLOv8s can reliably pick up, causing frequent missed-person
        # detections. Forklifts are large, high-contrast vehicles that
        # tolerate the lower input resolution much better, and that model
        # is already throttled below, so downscaling just it still
        # keeps most of the original FPS win.
        scale = self.config.detection_downscale
        heavy_frame = detect_frame
        if scale != 1.0:
            det_w = max(1, round(detect_frame.shape[1] * scale))
            det_h = max(1, round(detect_frame.shape[0] * scale))
            heavy_frame = cv2.resize(detect_frame, (det_w, det_h), interpolation=cv2.INTER_AREA)

        # The main detector (+ tracker) runs every frame -- it's what keeps
        # tracking/speed/zone logic smooth. The forklift model is
        # throttled: only re-run every heavy_model_interval_frames-th frame,
        # reusing the previous result (rescaled back to frame_size, so the
        # cache is a no-op to read) on the frames in between.
        run_heavy = self._frame_index % self.config.heavy_model_interval_frames == 0

        with self._detector_lock:
            results = self.detector.predict(
                detect_frame, verbose=False, device=self.config.device,
                conf=self.config.detection_conf, imgsz=self.config.detector_imgsz,
            )[0]
        detections = sv.Detections.from_ultralytics(results)
        detections = self._filter_implausible_person_boxes(detections)
        detections = self._filter_by_class_confidence(detections)

        if self.forklift_model is not None:
            if run_heavy:
                with self._forklift_lock:
                    forklift_results = self.forklift_model.predict(
                        heavy_frame, verbose=False, device=self.config.device,
                        conf=self.config.forklift_detection_conf,
                        imgsz=self.config.detector_imgsz,
                    )[0]
                forklift_detections = self._rescale_detections(
                    sv.Detections.from_ultralytics(forklift_results), scale
                )
                if len(forklift_detections) > 0:
                    forklift_detections.class_id = (
                        forklift_detections.class_id + FORKLIFT_CLASS_ID_OFFSET
                    )
                self._cached_forklift_detections = forklift_detections
            if self._cached_forklift_detections is not None and len(self._cached_forklift_detections) > 0:
                detections = sv.Detections.merge([detections, self._cached_forklift_detections])

        detections = self._dedup_vehicle_detections(detections)
        if self._restrict_offset is not None and len(detections) > 0:
            # Shift detections from detect_frame's crop-space back to
            # full-frame coordinates -- from here on (tracking, zones,
            # drawing) everything operates in the same full-frame space as
            # an unrestricted camera.
            ox, oy = self._restrict_offset
            detections.xyxy = detections.xyxy + np.array([ox, oy, ox, oy], dtype=detections.xyxy.dtype)
        # Before tracking, so a shadow never becomes a track: no PPE/exclusion/
        # separation alert and no heatmap hits from it.
        detections = self._filter_person_shadows(detections, frame)
        detections = self.tracker.update_with_detections(detections)
        self._frame_index += 1

        events: List[dict] = []
        banner_messages: List[str] = []
        zones_by_id = {zone.id: zone for zone in self.config.zones}

        # Pass 1: build per-track info (position, speed, zone membership).
        tracks: List[_TrackInfo] = []
        for i in range(len(detections)):
            track_id = detections.tracker_id[i]
            if track_id is None:
                continue
            xyxy = detections.xyxy[i]
            class_name = self._class_name(int(detections.class_id[i]))
            kind = self._object_kind(class_name)
            if kind == "other":
                continue

            gx, gy = self._ground_point(xyxy)
            # Updated unconditionally (even for a track about to be dropped
            # as a static structure below) so a track that's detected every
            # frame never goes stale/pruned purely because it's static --
            # otherwise its static-confirmation state would be evicted after
            # STALE_TRACK_TIMEOUT_S and the check would restart, flickering
            # it back on as "truck" periodically forever.
            self._track_last_seen[track_id] = ts

            zone_hits = [
                zone.id for zone in self.config.zones
                if cv2.pointPolygonTest(self.zone_polygons[zone.id], (gx, gy), False) >= 0
            ]

            if kind == "vehicle" and self.config.suppress_stationary_vehicles:
                # Always run the check (even if this frame won't act on the
                # result) so its internal state stays accurate for when the
                # object leaves an exclusion zone it's currently exempted in.
                is_static = self._is_static_structure(int(track_id), xyxy, ts)
                if is_static:
                    in_exclusion_zone = any(
                        zones_by_id[zid].rules.exclusion for zid in zone_hits
                    )
                    if self.config.suppress_stationary_vehicles_in_exclusion_zones or not in_exclusion_zone:
                        continue

            history = self.track_history[track_id]
            # An identical ground point to the last sample is a reused box (the
            # forklift model's cached detections between heavy frames), not a
            # measurement: recording it would show the vehicle frozen, then
            # jumping ahead on the next fresh box -- a speed spike.
            if not history or history[-1][:2] != (gx, gy):
                history.append((gx, gy, ts))
            while history and ts - history[0][2] > self.config.speed_window_s:
                history.popleft()
            speed_kmh = self._speed_kmh(history)

            tracks.append(_TrackInfo(
                track_id=int(track_id), xyxy=xyxy, class_name=class_name, kind=kind,
                point=(gx, gy), speed_kmh=speed_kmh, history=history, zone_hits=zone_hits,
            ))

        self.last_tracks = tracks

        events_, separation_lines = self._apply_rules(tracks, frame, ts)
        events.extend(events_)

        self._frames_since_prune += 1
        if self._frames_since_prune >= PRUNE_INTERVAL_FRAMES:
            self._frames_since_prune = 0
            self._prune_stale_tracks(ts)

        # Draw.
        for ti in tracks:
            color = ALERT_COLORS[ti.alerts[0]] if ti.alerts else (0, 255, 0)
            for alert in ti.alerts:
                banner_messages.append(
                    f"ALERT: track {ti.track_id} ({ti.class_name}) - {alert.replace('_', ' ')}"
                )
            self._draw_track(
                annotated, ti.xyxy, f"#{ti.track_id} {ti.class_name}", ti.speed_kmh,
                color, ti.history,
            )
        for p1, p2, dist_m in separation_lines:
            self._draw_separation_line(annotated, p1, p2, dist_m)

        # Zones are deliberately not drawn here: the Live Monitor draws them as an
        # opt-in overlay, and event snapshots add them via draw_zones().
        self._draw_alert_banner(annotated, banner_messages)
        return annotated, events

    def _apply_rules(
        self, tracks: List[_TrackInfo], frame: np.ndarray, ts: float
    ) -> Tuple[List[dict], List[Tuple[Tuple[float, float], Tuple[float, float], float]]]:
        """Evaluates exclusion/speed/PPE/separation rules against pre-built
        track info and mutates each track's `.alerts`. Split out from
        process_frame so it can be exercised directly with synthetic tracks
        in tests, without needing a real detector/video frame."""
        events: List[dict] = []
        zones_by_id = {zone.id: zone for zone in self.config.zones}
        vehicle_boxes = [t.xyxy for t in tracks if t.kind == "vehicle"]

        # Pass 2: per-track rules (exclusion, speed limit, PPE).
        for ti in tracks:
            for zone_id in ti.zone_hits:
                zone = zones_by_id[zone_id]
                # Stop zones are for vehicles only, whatever the zone's applies_to.
                if zone.rules.stop_required and ti.kind == "vehicle":
                    # Progress only, no event here -- the violation (never
                    # stopped) is only known once the track leaves the zone,
                    # checked below. `satisfied` latches True permanently for
                    # this track+zone once a long-enough stop is seen, so a
                    # vehicle that stops once then keeps moving still passes.
                    # Stopped = ground point stays within STOP_MAX_DRIFT_M of
                    # an anchor spot; moving further re-anchors and restarts
                    # the timer.
                    progress = self._stop_progress.setdefault(ti.track_id, {}).setdefault(
                        zone.id, {"anchor": None, "anchor_since": ts, "satisfied": False, "frames": 0}
                    )
                    progress["frames"] += 1
                    if not progress["satisfied"]:
                        anchor = progress["anchor"]
                        if (
                            anchor is None
                            or self.config.calibration.distance_m(anchor, ti.point) > STOP_MAX_DRIFT_M
                        ):
                            progress["anchor"], progress["anchor_since"] = ti.point, ts
                        elif ts - progress["anchor_since"] >= zone.rules.stop_min_seconds:
                            progress["satisfied"] = True

                if ti.kind not in zone.rules.applies_to:
                    continue
                if not zone.rules.is_active_at(ts):
                    continue

                if zone.rules.exclusion:
                    ti.alerts.append("exclusion")
                    events.append({
                        "type": "exclusion", "zone_id": zone.id,
                        "zone_name": zone.name, "track_id": ti.track_id,
                        "class_name": ti.class_name, "timestamp": ts,
                        "point": ti.point,
                    })

                if zone.rules.speed_limit_kmh is not None and ti.speed_kmh is not None:
                    if ti.speed_kmh > zone.rules.speed_limit_kmh:
                        ti.alerts.append("speeding")
                        events.append({
                            "type": "speeding", "zone_id": zone.id,
                            "zone_name": zone.name, "track_id": ti.track_id,
                            "class_name": ti.class_name, "speed_kmh": ti.speed_kmh,
                            "limit_kmh": zone.rules.speed_limit_kmh, "timestamp": ts,
                            "point": ti.point,
                        })

                # A driver in a forklift/car/truck cab isn't expected to be
                # in hi-vis (and mostly can't be seen anyway), so skip them.
                if (
                    zone.rules.ppe_required and ti.kind == "person"
                    and not any(self._is_driver_of(ti.xyxy, vb) for vb in vehicle_boxes)
                ):
                    if not self._check_ppe(ti.track_id, frame, ti.xyxy):
                        ti.alerts.append("missing_ppe")
                        events.append({
                            "type": "missing_ppe", "zone_id": zone.id,
                            "zone_name": zone.name, "track_id": ti.track_id,
                            "class_name": ti.class_name, "timestamp": ts,
                            "point": ti.point,
                            "hivis_pixels": self._hivis_counts.get(ti.track_id),
                            "hivis_min_pixels": self.config.hivis_min_pixels,
                        })

            # Zone-exit check for stop-required zones: fires once, at the
            # moment a track's ground point leaves a zone it was inside last
            # frame, if it never stayed put for `stop_min_seconds` while
            # inside (zone_hits itself has no
            # memory of previous frames, so that comparison happens here).
            prev_hits = self._track_last_zone_hits.get(ti.track_id, [])
            for zone_id in prev_hits:
                if zone_id in ti.zone_hits:
                    continue  # still inside -- not an exit
                zone = zones_by_id.get(zone_id)
                if zone is None or not zone.rules.stop_required or ti.kind != "vehicle":
                    continue
                progress = self._stop_progress.get(ti.track_id, {}).pop(zone_id, None)
                if (
                    progress is not None and not progress["satisfied"]
                    and progress["frames"] >= self.config.stop_min_frames_in_zone
                    and zone.rules.is_active_at(ts)
                ):
                    ti.alerts.append("failed_to_stop")
                    events.append({
                        "type": "failed_to_stop", "zone_id": zone.id,
                        "zone_name": zone.name, "track_id": ti.track_id,
                        "class_name": ti.class_name, "timestamp": ts,
                        "point": ti.point,
                    })
            self._track_last_zone_hits[ti.track_id] = list(ti.zone_hits)

        # Pass 3: cross-track pedestrian/vehicle separation, per zone.
        separation_lines: List[Tuple[Tuple[float, float], Tuple[float, float], float]] = []
        # People on a marked pedestrian walkway are exempt from separation
        # breaches in every zone, wherever the vehicle is (the walkway rule is
        # inherently about people, so it ignores the zone's applies_to).
        walkway_ids = {
            zone.id for zone in self.config.zones
            if zone.rules.pedestrian_walkway and zone.rules.is_active_at(ts)
        }
        # A person and a vehicle on opposite sides of a drawn barrier
        # (racking, pallet storage) are separated by it, whatever the distance.
        barrier_polys = [
            self.zone_polygons[zone.id] for zone in self.config.zones
            if zone.rules.barrier and zone.rules.is_active_at(ts) and zone.id in self.zone_polygons
        ]
        for zone in self.config.zones:
            if not zone.rules.pedestrian_vehicle_separation:
                continue
            if not zone.rules.is_active_at(ts):
                continue
            persons = [
                t for t in tracks
                if zone.id in t.zone_hits and t.kind == "person"
                and not walkway_ids.intersection(t.zone_hits)
            ]
            # Only a vehicle that is actually moving can breach separation: a
            # parked/idling forklift with someone walking past it isn't the
            # hazard this rule is for. Speed is None until the track has a
            # full history window, so a brand-new track isn't counted as
            # moving until it's confirmed to be.
            vehicles = [
                t for t in tracks
                if zone.id in t.zone_hits and t.kind == "vehicle"
                and t.speed_kmh is not None and t.speed_kmh > STOP_MAX_SPEED_KMH
            ]
            for p in persons:
                for v in vehicles:
                    if self._is_driver_of(p.xyxy, v.xyxy):
                        continue
                    dist_m = self.config.calibration.distance_m(p.point, v.point)
                    if dist_m < zone.rules.separation_min_distance_m and not self._is_separated(
                        frame, p, v, tracks, barrier_polys
                    ):
                        p.alerts.append("separation_breach")
                        v.alerts.append("separation_breach")
                        separation_lines.append((p.point, v.point, dist_m))
                        events.append({
                            "type": "separation_breach", "zone_id": zone.id,
                            "zone_name": zone.name,
                            "person_track_id": p.track_id, "vehicle_track_id": v.track_id,
                            "distance_m": dist_m,
                            "min_distance_m": zone.rules.separation_min_distance_m,
                            "timestamp": ts,
                            "point": ((p.point[0] + v.point[0]) / 2, (p.point[1] + v.point[1]) / 2),
                        })

        return events, separation_lines

    def _is_separated(
        self, frame: np.ndarray, p: "_TrackInfo", v: "_TrackInfo",
        tracks: List["_TrackInfo"], barrier_polys: List[np.ndarray],
    ) -> bool:
        """True if something sits between a person and a vehicle that are
        within separation distance: a drawn barrier zone the floor line
        between them crosses, or (if enabled) items visibly covering it."""
        if any(_segment_crosses_polygon(p.point, v.point, poly) for poly in barrier_polys):
            return True
        return self.config.separation_ignore_obstructed and self._is_floor_line_obstructed(
            frame, p.point, v.point, [t.xyxy for t in tracks]
        )

    @staticmethod
    def _is_floor_line_obstructed(
        frame: np.ndarray, a: Tuple[float, float], b: Tuple[float, float], track_boxes: List[np.ndarray],
    ) -> bool:
        """True if a long unbroken stretch of the floor line between two
        ground points isn't floor. The floor is sampled just below each
        point; stretches inside tracked boxes (the pair themselves, other
        people) are skipped, and short runs (floor markings, cables) don't
        count. Can't judge (no floor visible) -> False, so the breach stands."""
        frame_h, frame_w = frame.shape[:2]
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)

        def inside_track(x: float, y: float) -> bool:
            return any(bx1 <= x <= bx2 and by1 <= y <= by2 for bx1, by1, bx2, by2 in track_boxes)

        floors = []
        for gx, gy in (a, b):
            ys = range(int(gy) + 2, min(int(gy) + 2 + OBSTRUCTION_FLOOR_PATCH[1], frame_h))
            xs = range(max(int(gx) - OBSTRUCTION_FLOOR_PATCH[0], 0), min(int(gx) + OBSTRUCTION_FLOOR_PATCH[0], frame_w))
            patch = [hsv[y, x] for y in ys for x in xs if not inside_track(x, y)]
            if len(patch) >= 10:
                floors.append(np.median(np.array(patch, dtype=np.int16), axis=0))
        if not floors:
            return False

        n = int(hypot(b[0] - a[0], b[1] - a[1]))
        run = longest = sampled = 0
        for i in range(1, n):
            x = a[0] + (b[0] - a[0]) * i / n
            y = a[1] + (b[1] - a[1]) * i / n
            if inside_track(x, y):
                run = 0
                continue
            xi, yi = min(max(int(x), 1), frame_w - 2), min(max(int(y), 1), frame_h - 2)
            px = np.median(hsv[yi - 1:yi + 2, xi - 1:xi + 2].reshape(-1, 3).astype(np.int16), axis=0)
            is_floor = False
            for floor in floors:
                same_colour, ratio = _compare_to_floor(px[None], floor)
                if same_colour[0] and OBSTRUCTION_FLOOR_RATIO[0] <= ratio[0] <= OBSTRUCTION_FLOOR_RATIO[1]:
                    is_floor = True
                    break
            sampled += 1
            run = 0 if is_floor else run + 1
            longest = max(longest, run)
        return longest >= max(OBSTRUCTION_MIN_RUN_PX, OBSTRUCTION_MIN_RUN_FRACTION * sampled)

    def run_on_video(self, source, display: bool = False, output_path: Optional[str] = None):
        """Generator yielding (annotated_frame, events) for each frame of `source`."""
        cap = cv2.VideoCapture(source)
        if not cap.isOpened():
            raise RuntimeError(f"Could not open video source: {source}")

        writer = None
        try:
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                annotated, events = self.process_frame(frame)

                if output_path and writer is None:
                    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
                    h, w = annotated.shape[:2]
                    writer = cv2.VideoWriter(output_path, fourcc, 20.0, (w, h))
                if writer is not None:
                    writer.write(annotated)

                if display:
                    cv2.imshow("Vision Engine", annotated)
                    if cv2.waitKey(1) & 0xFF == ord("q"):
                        break

                yield annotated, events
        finally:
            cap.release()
            if writer is not None:
                writer.release()
            if display:
                cv2.destroyAllWindows()
