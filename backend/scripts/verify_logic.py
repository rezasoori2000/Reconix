"""Direct unit-style checks for the core algorithms in VisionEngine, since the
synthetic smoke-test clip has no real people/vehicles for YOLO to detect.
Validates: speed formula, hi-vis colour heuristic, PPE model inference,
zone point-in-polygon test.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2
import numpy as np

from collections import deque as _deque

from app.config import CalibrationConfig, EngineConfig, Zone, ZoneRules
from app.vision_engine import VisionEngine, _TrackInfo

BASE_DIR = Path(__file__).resolve().parent.parent
PPE_MODEL_PATH = BASE_DIR / "models" / "ppe_model.pt"

failures = []


def check(name, condition):
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}")
    if not condition:
        failures.append(name)


config = EngineConfig(
    zones=[
        Zone(
            id="z1", name="test-zone",
            polygon=[[100, 100], [300, 100], [300, 300], [100, 300]],
            rules=ZoneRules(exclusion=True),
        ),
        Zone(
            id="z2", name="separation-zone",
            polygon=[[0, 0], [1000, 0], [1000, 1000], [0, 1000]],
            rules=ZoneRules(
                pedestrian_vehicle_separation=True, separation_min_distance_m=3.0,
                applies_to=["person", "vehicle"],
            ),
        ),
    ],
    calibration=CalibrationConfig(meters_per_pixel=0.02),
    ppe_model_path=str(PPE_MODEL_PATH) if PPE_MODEL_PATH.exists() else None,
    device="cuda",
)
engine = VisionEngine(config)

# 1. Speed formula: 100px over 1s at 0.02 m/px = 2m/s = 7.2 km/h
history = [(0.0, 0.0, 0.0), (100.0, 0.0, 1.0)]
from collections import deque
speed = engine._speed_kmh(deque(history, maxlen=2))
check(f"speed calc: 100px/1s @0.02m/px -> 7.2km/h (got {speed:.2f})", abs(speed - 7.2) < 0.01)

# 2. Zone point-in-polygon
poly = engine.zone_polygons["z1"]
inside = cv2.pointPolygonTest(poly, (200.0, 200.0), False) >= 0
outside = cv2.pointPolygonTest(poly, (500.0, 500.0), False) >= 0
check("point (200,200) is inside test-zone polygon", inside)
check("point (500,500) is outside test-zone polygon", not outside)

# 3. Hi-vis colour heuristic
orange_crop = np.zeros((100, 100, 3), dtype=np.uint8)
orange_crop[:, :] = (0, 140, 255)  # BGR bright orange
gray_crop = np.full((100, 100, 3), 90, dtype=np.uint8)
# dark clothes with a visible face/arms: skin tone (HSV ~12,75,120) must not pass as hi-vis
skin_crop = np.full((100, 100, 3), 30, dtype=np.uint8)
skin_crop[10:40, 30:70] = cv2.cvtColor(np.uint8([[[12, 75, 120]]]), cv2.COLOR_HSV2BGR)[0, 0]
# pale, shaded lime vest as seen on site (HSV ~51,77,90)
lime_crop = np.full((100, 100, 3), 30, dtype=np.uint8)
lime_crop[40:60, 40:60] = cv2.cvtColor(np.uint8([[[51, 77, 90]]]), cv2.COLOR_HSV2BGR)[0, 0]
check("heuristic detects hi-vis orange crop as True", bool(engine._heuristic_hivis_check(orange_crop)))
check("heuristic detects plain gray crop as False", not engine._heuristic_hivis_check(gray_crop))
check("heuristic: skin-toned face/arms is NOT hi-vis", not engine._heuristic_hivis_check(skin_crop))
check("heuristic: pale shaded lime vest IS hi-vis", bool(engine._heuristic_hivis_check(lime_crop)))
person = np.array([480, 100, 520, 200], dtype=np.float32)
# A tight tracker box that clips the vest: it spills a few px past the box edge.
clipped = np.full((540, 960, 3), 90, dtype=np.uint8)
clipped[96:130, 476:524] = cv2.cvtColor(np.uint8([[[51, 120, 160]]]), cv2.COLOR_HSV2BGR)[0, 0]
check("vest clipped by a tight box IS hi-vis",
      sum(engine._hivis_pixel_counts(clipped, person).values()) >= engine.config.hivis_min_pixels)
# Real site crops of people in vests (event snapshots flagged missing PPE),
# at the site's settings: yellow 0.8, orange 0.2, purple 0.33, 3 px. Each is
# set in a frame whose surroundings continue the crop's edge colours (a
# yellowish floor, or a vest the box cut through) -- must still pass.
from dataclasses import replace as _replace
_saved_cfg = engine.config
engine.config = _replace(_saved_cfg, hivis_yellow_min_saturation=51, hivis_orange_min_saturation=204,
                         hivis_purple_min_saturation=171, hivis_min_pixels=3)
for _path in sorted((Path(__file__).parent / "fixtures" / "hivis").glob("vest_*.png")):
    _crop = cv2.imread(str(_path))[2:-2, 2:-2]  # drop the drawn box outline
    _h, _w = _crop.shape[:2]
    _frame = np.full((540, 960, 3), 90, np.uint8)
    _frame[200 - _h:200 + 2 * _h, 400 - _w:400 + 2 * _w] = cv2.copyMakeBorder(
        _crop, _h, _h, _w, _w, cv2.BORDER_REPLICATE)
    _counts = engine._hivis_pixel_counts(_frame, np.array([400, 200, 400 + _w, 200 + _h], np.float32))
    check(f"site crop {_path.name} IS hi-vis {_counts}", sum(_counts.values()) >= engine.config.hivis_min_pixels)
engine.config = _saved_cfg

# 3b. Missing PPE only after ppe_min_failed_checks separate failed checks;
# one passing check clears the track for good. Bypasses the PPE model.
saved_model = engine.ppe_model
engine.ppe_model = None
grey_frame = np.full((540, 960, 3), 90, dtype=np.uint8)
box = np.array([400, 100, 440, 200], dtype=np.float32)
min_fails = engine.config.ppe_min_failed_checks
results = []
for i in range(min_fails * engine.config.heavy_model_interval_frames):
    engine._frame_index = i
    results.append(engine._check_ppe(901, grey_frame, box))
check(f"no-vest track passes until {min_fails} checks fail", all(results[:-1]) and not results[-1])
check(
    "failed check records hi-vis pixel counts",
    {k: engine._hivis_counts[901][k] for k in ("yellow", "orange", "purple", "stripe")}
    == {"yellow": 0, "orange": 0, "purple": 0, "stripe": 0},
)
vest_frame = grey_frame.copy()
vest_frame[120:150, 405:435] = cv2.cvtColor(np.uint8([[[51, 77, 90]]]), cv2.COLOR_HSV2BGR)[0, 0]
engine._frame_index = 1000
engine._check_ppe(902, vest_frame, box)
engine._frame_index = 2000
check("track once seen in hi-vis stays compliant", engine._check_ppe(902, grey_frame, box))
engine.ppe_model = saved_model

# 3c. Shadow filter: a "person" box that's only darkened floor, touching a
# real person, is dropped; real people (lone, side by side, hi-vis) are kept.
import supervision as sv


def hsv_px(h, s, v):
    return cv2.cvtColor(np.uint8([[[h, s, v]]]), cv2.COLOR_HSV2BGR)[0, 0]


FLOOR, SHADOW = hsv_px(17, 104, 208), hsv_px(17, 104, 115)  # site floor + its shadow


def draw_person(img, x, top=(255, 255, 255)):
    img[100:115, x + 8:x + 22] = hsv_px(10, 90, 170)  # head (skin)
    img[115:150, x + 4:x + 26] = top  # shirt / vest
    img[150:190, x + 6:x + 24] = (40, 40, 40)  # dark trousers


def draw_shadow(img, x):
    img[105:190, x + 6:x + 24] = SHADOW


def person_dets(*xs):
    person_id = next(cid for cid, name in engine.class_names.items() if name == "person")
    return sv.Detections(
        xyxy=np.array([[x, 98, x + 30, 192] for x in xs], dtype=np.float32),
        class_id=np.full(len(xs), person_id), confidence=np.full(len(xs), 0.5, dtype=np.float32),
    )


def kept_xs(img, *xs):
    return sorted(int(b[0]) for b in engine._filter_person_shadows(person_dets(*xs), img).xyxy)


scene = np.full((300, 600, 3), FLOOR, dtype=np.uint8)
draw_person(scene, 100)
draw_shadow(scene, 130)
check("shadow next to a person is dropped, person kept", kept_xs(scene, 100, 130) == [100])
scene = np.full((300, 600, 3), FLOOR, dtype=np.uint8)
draw_person(scene, 100, top=hsv_px(40, 120, 200))  # hi-vis vest
draw_shadow(scene, 130)
check("hi-vis worker kept, their shadow dropped", kept_xs(scene, 100, 130) == [100])
scene = np.full((300, 600, 3), FLOOR, dtype=np.uint8)
draw_person(scene, 100)
draw_person(scene, 130, top=(60, 60, 60))
check("two people side by side are both kept", kept_xs(scene, 100, 130) == [100, 130])
scene = np.full((300, 600, 3), FLOOR, dtype=np.uint8)
draw_person(scene, 100)
draw_shadow(scene, 400)  # shadow-like figure with no person touching it
check("shadow-like box not touching a person is kept", kept_xs(scene, 100, 400) == [100, 400])
engine.config.ignore_person_shadows = False
scene = np.full((300, 600, 3), FLOOR, dtype=np.uint8)
draw_person(scene, 100)
draw_shadow(scene, 130)
check("shadow filter off keeps everything", kept_xs(scene, 100, 130) == [100, 130])
engine.config.ignore_person_shadows = True

# 3d. Reflective stripes: a dark jacket with white tape passes the PPE check;
# a plain dark jacket on a bright floor and a white shirt don't.
saved_model = engine.ppe_model
engine.ppe_model = None
JACKET = (60, 35, 40)  # BGR navy
stripe_box = np.array([100, 98, 130, 192], dtype=np.float32)


def ppe_scene(top, stripes=False):
    img = np.full((300, 600, 3), FLOOR, dtype=np.uint8)
    draw_person(img, 100, top=top)
    if stripes:
        img[118:146, 113:117] = (235, 235, 235)  # vertical tape
        img[138:142, 105:125] = (235, 235, 235)  # waist band
    return img


check("dark jacket with reflective stripes passes", engine._check_ppe_uncached(ppe_scene(JACKET, True), stripe_box))
check("plain dark jacket on bright floor fails", not engine._check_ppe_uncached(ppe_scene(JACKET), stripe_box))
check("white shirt is not a stripe", not engine._check_ppe_uncached(ppe_scene((245, 245, 245)), stripe_box))
engine.config.accept_reflective_stripes = False
check("stripes off: striped jacket fails", not engine._check_ppe_uncached(ppe_scene(JACKET, True), stripe_box))
engine.config.accept_reflective_stripes = True
engine.ppe_model = saved_model

# 4. PPE model inference doesn't crash and returns a bool
if engine.ppe_model is not None:
    xyxy = np.array([0, 0, 100, 100], dtype=np.float32)
    frame = np.full((200, 200, 3), (0, 140, 255), dtype=np.uint8)
    result = engine._check_ppe_uncached(frame, xyxy)
    check(f"PPE model inference runs and returns bool (got {result})", isinstance(result, bool))
else:
    print("[SKIP] PPE model not loaded")

# 5. Pedestrian/vehicle separation (Stage 2): exercised directly via
# _apply_rules with synthetic tracks, bypassing the detector entirely.
dummy_frame = np.zeros((10, 10, 3), dtype=np.uint8)


def make_track(track_id, kind, x, y):
    # Vehicles move at 8 km/h: only a moving vehicle can breach separation.
    return _TrackInfo(
        track_id=track_id, xyxy=np.array([x - 5, y - 5, x + 5, y + 5], dtype=np.float32),
        class_name="person" if kind == "person" else "truck", kind=kind,
        point=(float(x), float(y)), speed_kmh=8.0 if kind == "vehicle" else None,
        history=_deque(maxlen=1), zone_hits=["z2"],
    )


person = make_track(101, "person", 0, 0)
vehicle_close = make_track(102, "vehicle", 100, 0)  # 100px * 0.02m/px = 2.0m < 3m
events, lines = engine._apply_rules([person, vehicle_close], dummy_frame, 0.0)
breach_events = [e for e in events if e["type"] == "separation_breach"]
check(
    f"separation breach fires at 2.0m < 3m threshold (got {len(breach_events)} events, "
    f"dist={breach_events[0]['distance_m'] if breach_events else None})",
    len(breach_events) == 1 and abs(breach_events[0]["distance_m"] - 2.0) < 0.01,
)

person2 = make_track(201, "person", 0, 0)
vehicle_far = make_track(202, "vehicle", 500, 0)  # 500px * 0.02m/px = 10.0m > 3m
events2, _ = engine._apply_rules([person2, vehicle_far], dummy_frame, 0.0)
check(
    "no separation breach at 10.0m (> 3m threshold)",
    len([e for e in events2 if e["type"] == "separation_breach"]) == 0,
)


def breaches(tracks, frame=dummy_frame):
    return len([e for e in engine._apply_rules(tracks, frame, 0.0)[0] if e["type"] == "separation_breach"])


# 5b. Barrier zone: a pair on opposite sides of it isn't a breach; one end
# inside it (person standing in the racking zone) still is.
engine.config.zones.append(Zone(
    id="z3", name="racking", polygon=[[40, -50], [60, -50], [60, 50], [40, 50]],
    rules=ZoneRules(barrier=True),
))
engine.zone_polygons["z3"] = np.array(engine.config.zones[-1].polygon, dtype=np.int32)
check("barrier between person and vehicle: no breach",
      breaches([make_track(301, "person", 0, 0), make_track(302, "vehicle", 100, 0)]) == 0)
check("barrier off to the side: breach still fires",
      breaches([make_track(303, "person", 0, 100), make_track(304, "vehicle", 100, 100)]) == 1)
check("person standing inside the barrier zone: breach still fires",
      breaches([make_track(305, "person", 50, 0), make_track(306, "vehicle", 120, 0)]) == 1)
engine.config.zones.pop()
del engine.zone_polygons["z3"]

# 5c. Obstruction check (opt-in): items covering the floor line between them.
grey_floor = np.full((300, 600, 3), (100, 100, 100), dtype=np.uint8)
blocked_floor = grey_floor.copy()
blocked_floor[60:160, 230:290] = (60, 120, 200)  # stack of cardboard boxes across the line
marked_floor = grey_floor.copy()
marked_floor[60:160, 258:262] = (0, 220, 255)  # 4px yellow floor marking across the line
pair = lambda: [make_track(401, "person", 200, 120), make_track(402, "vehicle", 320, 120)]  # 120px = 2.4m
engine.config.separation_ignore_obstructed = True
check("obstruction on: items between them -> no breach", breaches(pair(), blocked_floor) == 0)
check("obstruction on: clear floor -> breach", breaches(pair(), grey_floor) == 1)
check("obstruction on: thin floor marking isn't an obstruction", breaches(pair(), marked_floor) == 1)
engine.config.separation_ignore_obstructed = False
check("obstruction off (default): items between them still breach", breaches(pair(), blocked_floor) == 1)

# 6. Time-restricted zone: violation only fires inside the from/to window.
import datetime

restricted_zone_rules = ZoneRules(
    exclusion=True, time_restriction_enabled=True, from_time="09:00", to_time="17:00",
)
in_window_ts = datetime.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
out_of_window_ts = datetime.datetime.now().replace(hour=20, minute=0, second=0, microsecond=0).timestamp()
check("time-restricted rule active at 12:00 within 09:00-17:00", restricted_zone_rules.is_active_at(in_window_ts))
check("time-restricted rule inactive at 20:00 outside 09:00-17:00", not restricted_zone_rules.is_active_at(out_of_window_ts))

overnight_zone_rules = ZoneRules(
    exclusion=True, time_restriction_enabled=True, from_time="22:00", to_time="06:00",
)
late_ts = datetime.datetime.now().replace(hour=23, minute=0, second=0, microsecond=0).timestamp()
midday_ts = datetime.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
check("overnight window (22:00-06:00) active at 23:00", overnight_zone_rules.is_active_at(late_ts))
check("overnight window (22:00-06:00) inactive at 12:00", not overnight_zone_rules.is_active_at(midday_ts))

# 6b. Stop zones are for vehicles only, whatever the zone's applies_to:
# a person walking through never gets failed_to_stop; a vehicle does.
engine.config.zones.append(Zone(
    id="z4", name="stop-sign", polygon=[[0, 0], [1000, 0], [1000, 1000], [0, 1000]],
    rules=ZoneRules(stop_required=True, stop_min_seconds=1.0, applies_to=["person", "vehicle"]),
))
def failed_to_stop(track_id, kind):
    """Moves a track 100 px (2 m) per 0.2 s through z4 and out again."""
    fired = 0
    for step, hits in enumerate((["z4"], ["z4"], ["z4"], [])):
        t = make_track(track_id, kind, step * 100, 0)
        t.zone_hits = hits
        fired += sum(e["type"] == "failed_to_stop" for e in engine._apply_rules([t], dummy_frame, step * 0.2)[0])
    return fired
check("stop zone: person walking through is NOT failed_to_stop", failed_to_stop(401, "person") == 0)
check("stop zone: vehicle driving through IS failed_to_stop", failed_to_stop(402, "vehicle") == 1)
engine.config.zones[-1].rules.applies_to = ["person"]
check("stop zone set to people only: vehicle still checked", failed_to_stop(403, "vehicle") == 1)
engine.config.zones.pop()

# 7. Forklift/tug model's label beats the COCO "truck" on the same vehicle,
# including COCO boxing a forklift plus its load; separate vehicles both stay.
import supervision as sv
from app.vision_engine import FORKLIFT_CLASS_ID_OFFSET

engine.class_names.setdefault(FORKLIFT_CLASS_ID_OFFSET, "forklift")
coco_truck = next(cid for cid, name in engine.class_names.items() if name == "truck")


def dedup_names(boxes, class_ids, confs):
    kept = engine._dedup_vehicle_detections(sv.Detections(
        xyxy=np.array(boxes, dtype=float), class_id=np.array(class_ids),
        confidence=np.array(confs, dtype=float),
    ))
    return sorted(engine._class_name(int(c)) for c in kept.class_id)


check(
    "front-view forklift: higher-confidence COCO truck box dropped",
    dedup_names([[100, 100, 200, 300], [105, 110, 200, 290]],
                [coco_truck, FORKLIFT_CLASS_ID_OFFSET], [0.83, 0.5]) == ["forklift"],
)
check(
    "loaded forklift: COCO truck around forklift+load dropped",
    dedup_names([[100, 100, 400, 300], [100, 120, 220, 300]],
                [coco_truck, FORKLIFT_CLASS_ID_OFFSET], [0.9, 0.5]) == ["forklift"],
)
check(
    "separate truck and forklift: both kept",
    dedup_names([[0, 0, 300, 200], [350, 100, 450, 250]],
                [coco_truck, FORKLIFT_CLASS_ID_OFFSET], [0.9, 0.6]) == ["forklift", "truck"],
)

print()
if failures:
    print(f"{len(failures)} check(s) FAILED: {failures}")
    sys.exit(1)
print("All checks passed.")
