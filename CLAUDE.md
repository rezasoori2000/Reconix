# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

**Also read `CHANGELOG.md`** -- a dated log of recent feature work (what changed, why, how it was
verified, and open follow-ups / production caveats) that this file only summarises.

## What this app is

"APL Security Monitor" — a self-hosted security-camera monitoring system with real-time object
detection (person/vehicle/forklift), zone-based hazard rules (exclusion zones, PPE compliance,
pedestrian/vehicle separation, speed limits, time-of-day restrictions), live streaming, alerting,
heatmaps, and an incident-review/coaching workflow. Two independent apps in one repo:

- `backend/` — FastAPI + SQLAlchemy + YOLO (ultralytics) + OpenCV, talks to SQL Server.
- `frontend/` — React 19 + TypeScript + Vite + Tailwind, talks to the backend over REST + WebSockets.

They are developed and run independently (no monorepo tooling, no shared package). Run both when
testing an end-to-end change.

---

# BACKEND (`backend/`)

## Stack

FastAPI, Python 3.12, SQLAlchemy 2.0 (`Mapped`/`mapped_column` style), SQL Server via
`mssql+pyodbc`, `ultralytics.YOLO` for detection, `supervision` (`sv.ByteTrack`, `sv.Detections`)
for tracking/NMS, OpenCV for capture/annotation. No pyproject.toml — deps are in
`backend/requirements.txt` (unpinned). Note: SQLAlchemy and pyodbc are actually required but are
**not listed** in requirements.txt — install them manually if setting up a fresh venv.

## Commands

There is no documented build/lint/test tooling — no ruff/flake8/black config, no pytest suite, no
CI. This is the actual state of the repo, not an omission from this doc.

```bash
# setup (from backend/)
python -m venv venv
venv\Scripts\pip install -r requirements.txt   # then also: pip install sqlalchemy pyodbc

# run (from backend/)
venv\Scripts\uvicorn app.main:app --reload
```

- No `pytest` suite exists. `backend/scripts/` has standalone manual/integration scripts run
  directly with `python scripts/<name>.py` (e.g. `test_multi_camera.py` spins up a `TestClient`
  against real cameras/websockets and just prints/asserts — not wired to a runner).
- No Alembic. Tables are created via `Base.metadata.create_all()` in `main.py` at startup. Columns
  added after initial deployment are patched on via a hand-rolled `_add_missing_columns()` in
  `main.py`, which runs raw `ALTER TABLE ... ADD` statements guarded by
  `INFORMATION_SCHEMA.COLUMNS` checks. **When adding a new model column, add it to the model AND to
  `_add_missing_columns()`** or existing databases won't pick it up.

## Architecture

### Entry point & wiring

`app/main.py` builds the FastAPI `app`, runs `create_all` + `_add_missing_columns` +
`crud.seed_default_admin` on startup, resolves optional model paths
(`backend/models/{ppe,forklift}_model.pt`) and monkey-patches them onto
`camera_manager` module globals, calls `camera_manager.start_all()` on startup / `stop_all()` on
shutdown, and runs a background `_pump_alerts` task that drains the shared alert queue onto the
`/ws/alerts` broadcaster.

Routers are mounted with `dependencies=[Depends(auth.get_current_user)]` (i.e. login required) for
everything except `auth` (login itself) and `GET /api/health`. `users` and `roles` additionally
gate on `Depends(auth.require_admin)` at the router level.

### Database schema (`app/models.py`)

- **Camera** (`cameras`) — `id, name, source_type("ip"|"webcam"|"fisheye"|"fisheye_view"), protocol("rtsp"|"http"|
  "https")?, ip?, port?, stream_path?, username?, password?` (plaintext camera creds),
  `device_index?, is_enabled(bool, default True)`, plus fisheye de-warp calibration (only
  meaningful when `source_type == "fisheye"`, null until calibrated on the Fisheye Setup page):
  `fisheye_center_x?, fisheye_center_y?, fisheye_radius_x?, fisheye_radius_y?` (all ratios 0-1 of
  the *raw* camera frame's width/height — the lens circle is modelled as an ellipse, not assumed
  perfectly round) and `fisheye_inner_radius?` (ratio 0-1 of the outer radius, to exclude the area
  directly under the camera). See "Fisheye camera de-warping" below.
  `restricted_zone_id?` (plain INT -> `zones.id`, deliberately **not** a ForeignKey: with
  `zones.camera_id` -> cameras CASCADE, SQL Server rejects the cycle and `create_all` failed on a
  fresh DB; `crud.delete_zone` nulls it instead) — when set, this camera's
  live view *and* detection are both restricted to just that one zone (masked + cropped to its
  polygon before the detector ever runs), rather than the normal full-frame detect + filter-by-
  zone-membership. See "Zone-only camera view" below.
  `fisheye_parent_id?` (plain INT, deliberately **not** a ForeignKey -- SQL Server rejects
  self-referencing cascades), `view_direction_deg?, view_tilt_deg?, view_fov_deg?` — only for
  `source_type == "fisheye_view"`: a virtual view cut out of the parent `"fisheye"` camera, with no
  connection settings of its own. See "Fisheye views" below.
- **ZoneType** (`zone_types`) — reusable rule presets. `id, name, description?, applies_to("person"|
  "vehicle"|"both", default "person"), rule_exclusion(bool), rule_ppe(bool),
  rule_pedestrian_vehicle_separation(bool), default_max_speed_kmh?, default_separation_min_distance_m
  (default 3.0), time_restriction_enabled(bool), default_from_time?("HH:MM"), default_to_time?
  ("HH:MM"), is_system(bool)` (seeded types are non-deletable).
- **Zone** (`zones`) — per-camera drawn zone. `id, camera_id`→cameras (CASCADE), `zone_type_id`→
  zone_types (SET NULL, optional), `name, polygon_points`(JSON `[[x,y],...]`), plus the same rule
  fields as ZoneType minus the "default_" prefix (`applies_to, max_speed_kmh, rule_exclusion,
  rule_ppe, rule_pedestrian_vehicle_separation, separation_min_distance_m,
  time_restriction_enabled, from_time?, to_time?`). The `from_time`/`to_time` window fields are the
  most recent schema addition (commit `fcfc20c`).
- **Calibration** (`calibrations`) — `id, camera_id`→cameras (CASCADE), `name, line_points`(JSON,
  2 points = reference line, or 4 = ground-rectangle corners in order, convexity validated in
  `schemas`), `real_world_meters(default 1.0)` (line length / rectangle side 1→2),
  `real_world_width_m?` (rectangle side 2→3), `pixels_per_meter`(derived = first segment's pixel
  length / real_world_meters), `is_active(bool)` — only one active calibration per camera, enforced
  in `crud.activate_calibration`. A 4-point calibration becomes a homography
  (`config_loader.ground_homography`, image → ground metres) on `CalibrationConfig.homography`.
- **Event** (`events`) — a fired alert/incident. `id, camera_id?, zone_id?, zone_name, policy_type`
  (human-readable, from `risk.score_event`), `risk_score(int 1-10), track_id?, person_track_id?,
  vehicle_track_id?` (last two for separation_breach events), `raw_payload`(JSON, full vision-engine
  event dict), `timestamp, status("to_review"|"coached"|"archived"|"dismissed"), has_snapshot(bool)`,
  `assigned_to?` (username of the coach it's assigned to; plain string, not FK).
  **Retention** (`main._retention_loop`, hourly): coached events older than Detection Settings'
  `archive_coached_after_days` (default 7, 0 = never) become `archived` (Coaching Workbench Archived
  tab); archived events older than `delete_archived_after_days` (default 0 = never; must exceed the
  archive days) are hard-deleted like a dismiss, in batches of 500. Both count from the event's own
  `timestamp`. Deleting also drops them from Analytics (it reads `events`).
  **Dismissing deletes the event** (row + comments + snapshot JPEG in
  `backend/data/event_snapshots/{id}.jpg`) rather than storing `status="dismissed"`, so "dismissed"
  should never be persisted any more; `crud.get_events` with no status filter also excludes any
  leftover `dismissed` rows (e.g. from a server not yet upgraded).
- **Role** (`roles`) — `id, name(unique), pages`(JSON list of allowed frontend route keys, see
  `schemas.PAGE_KEYS`), `is_system(bool)` (the built-in "Admin" role bypasses the `pages` allowlist
  entirely).
- **User** (`users`) — `id, username(unique), password_hash, password_salt, role_id`→roles,
  `is_system(bool)` (seeded "admin" user).
- **UserSession** (`user_sessions`) — `token`(PK, bearer token), `user_id`→users (CASCADE),
  `created_at`. **No expiry field — sessions never expire automatically.**
- **LoginRecord** (`login_records`) — `id, username, logged_in_at, ip_address?`, one row per
  successful `POST /api/auth/login` (failed logins aren't recorded). Feeds the Login Report.
- **HeatmapCell** (`heatmap_cells`) — `id, camera_id`→cameras (CASCADE), `day`("YYYY-MM-DD"),
  `metric`(class name like "person"/"truck"/"forklift", or "violation:<event_type>"),
  `grid_row, grid_col, count`. Unique on (camera_id, day, metric, grid_row, grid_col). Grid is fixed
  25 rows × 40 cols (`app/heatmap.py`).
- **EventComment** (`event_comments`) — `id, event_id`→events (CASCADE), `text, created_at, author?`
  (username of the logged-in writer, plain string not FK; null on old rows). Sending an incident
  email also writes a comment `Emailed snapshot to <address>` by the sender -- that's the email audit trail.

### API surface (all under `/api`, all require login unless noted)

| Router | Path prefix | Notes |
|---|---|---|
| `auth.py` | `/api/auth` | `POST /login` (no auth), `POST /logout`, `GET /me` |
| `cameras.py` | `/api/cameras` | CRUD + `GET /{id}/status`, `POST /{id}/restart`. Create/update/delete all call `camera_manager.on_camera_changed`/`on_camera_removed` to hot start/stop the worker (deleting a fisheye camera also deletes its views). Fisheye: `GET|PUT /{id}/fisheye-views`, `POST /{id}/fisheye/detect-circle`. |
| `camera_feed.py` | `/api/camera` | `GET /snapshot?camera_id=` — latest de-warped/clean JPEG from the live worker (503 if none yet). `GET /snapshot-raw?camera_id=` — fisheye cameras only: the still-circular pre-de-warp frame, used by Fisheye Setup. `GET /fisheye-view-preview?camera_id=&direction=&tilt=&fov=[&cx&cy&rx&ry]` — 640×360 render of one virtual view |
| `zones.py` | `/api/zones` | CRUD, optional `?camera_id=` filter on list; writes restart the affected camera's worker |
| `zone_types.py` | `/api/zone-types` | CRUD; delete blocked (400) if `is_system` |
| `calibration.py` | `/api/calibration` | CRUD + `GET /active?camera_id=`, `POST /{id}/activate` (deactivates siblings) |
| `events.py` | `/api/events` | `GET ""` (filter by status/camera_id, paginated; no status = everything except dismissed), `PATCH /{id}` (status; `"dismissed"` hard-deletes via `delete_events_and_snapshots`), `POST /bulk-status` (`{ids[], status}`, max 1000; `"dismissed"` deletes), `GET /{id}/snapshot`, `POST /{id}/email` (Azure email, 503 if unconfigured), `GET|POST /{id}/comments`, `POST /{id}/assign` (`{username\|null}`, only users who can open /coaching -- `GET /assignable-users`; logged as a comment), `GET /assigned-to-me/count` (to_review only; header button, checked once per login), `GET ""?assigned_to=` |
| `analytics.py` | `/api/analytics` | Incident breakdown (all take `date_from`/`date_to` inclusive, `camera_id`, `rule_type`; grouped by `raw_payload.type`, not `policy_type` which embeds values): `/incidents-by-rule-type` (pie), `/incidents-by-camera`, `/top-zones?limit=10`, `/incidents-over-time?granularity=day|week|month` (zero-filled), `/incidents-by-hour` (24 rows), `/open-by-assignee` (to_review, ignores dates, Unassigned last) -- all stacked `{key,name,total,counts}`; `/coaching-status` (pie), `/backlog-age` (to_review, ignores dates), `/speeding` (`{over_limit, by_camera}`), `/activity-vs-incidents` (Usage Heatmap hits / (TARGET_FPS*60) = approx. minutes in view, + incidents per 100 min). Frontend: `components/IncidentBreakdown.tsx` |
| `heatmap.py` | `/api/heatmap` | `GET /usage-options`, `/violation-options`, `/usage`, `/violations` (all return `{rows, cols, grid, max_count}`) |
| `reports.py` | `/api/reports` | `GET /logins?username=&date_from=&date_to=` (dates inclusive, newest first), `GET /logins/usernames`, `GET /logins/summary` (per day zero-filled + per user; charts on the Login Report page). Gated server-side by `auth.require_page("/reports/logins")` (admin or a role granted that page) |
| `users.py` | `/api/users` | **admin-only**, CRUD + reset-password. `PUT` edits username/role (built-in admin: 400 -- renaming it would re-seed `admin`); a rename also rewrites `events.assigned_to` + `event_comments.author`, login records keep the old name |
| `roles.py` | `/api/roles` | **admin-only**, CRUD + `GET /pages` (returns `PAGE_KEYS`) |

Plus in `main.py` directly: `GET /api/health` (no auth), `WS /ws/stream/{camera_id}?token=` (binary
JPEG frames), `WS /ws/alerts?token=` (JSON alert broadcast). WebSockets take the bearer token as a
`?token=` query param (can't set headers on WS) and close with code 1008 if invalid.

### Camera worker / detection pipeline (`app/camera_manager.py` + `app/vision_engine.py`)

One daemon-thread `_CameraWorker` per **enabled** camera, each with its own `VisionEngine` instance
(own tracker/history so state never leaks across cameras), a bounded `asyncio.Queue` (maxsize=2,
drop-oldest) feeding its `/ws/stream/{id}` connections, and pushing onto one shared `alert_queue`.
`camera_manager.start_all()` runs at app startup and **skips disabled cameras**; any Camera/Zone/
Calibration write calls `on_camera_changed`, which fully stops and (if `is_enabled`) restarts the
worker — there is no hot-reload of zones/calibration into a running worker, only full restart.

Key constants (`camera_manager.py`): `TARGET_FPS=18`, `FRAME_QUEUE_MAXSIZE=2`,
`RECONNECT_DELAY_S=3.0`, `HEATMAP_FLUSH_INTERVAL_S=30.0`, `FRAME_SIZE=(960,540)` (fixed — all
zones/calibration/streaming operate in this coordinate space), `HEAVY_MODEL_INTERVAL_FRAMES=4`
(forklift/PPE models only re-run every 4th frame, cached in between; main
person/vehicle detector + tracker run every frame).

Worker loop: every camera is read by a `_SharedCapture` thread (`cv2.VideoCapture` on the
camera's RTSP/HTTP URL, basic-auth embedded, or webcam index) that reads as fast as the camera
sends and keeps only the **newest** frame plus its arrival time; the worker processes that frame
and passes the arrival time to `VisionEngine.process_frame(frame, ts)` -- so a worker slower than
the camera skips frames (no growing live-view lag) and speed uses capture time, not processing
time. Status cycles `starting → connected → reconnecting/error → stopped`. A bad camera never
crashes other workers or the app (top-level `except Exception` sets status="error" and retries after
`RECONNECT_DELAY_S`). `last_error` has credentials redacted before being exposed via
`GET /{id}/status`. Per frame: resize to `FRAME_SIZE`, keep a clean copy for `/snapshot`, run
`VisionEngine.process_frame()` → `(annotated_frame, events)`, JPEG-encode (quality 80) and push to
the stream queue, record per-track Usage Heatmap hits, dedupe ongoing breaches into single incidents
via `_IncidentTracker` (keyed by `_incident_key()`: zone_id + type + track_id, or person/vehicle
track pair for separation_breach — fires once per breach, not once per frame; an incident only ends
after `INCIDENT_COOLDOWN_S`=60s without firing, and a *new* track id appearing near an open
incident of the same zone+rule is merged into it, since that's usually the same person re-acquired
by the tracker after an occlusion; ByteTrack's `lost_track_buffer` is also raised to 90 frames
≈5s for the same reason), persist via
`crud.create_event` + save the annotated frame as the event snapshot, push an alert payload onto
`alert_queue`. Heatmap counts are buffered in-memory and flushed to DB every 30s, not per-frame.

**`VisionEngine.process_frame` pipeline** (`vision_engine.py`):
1. Main YOLO detector (`yolov8s.pt`, conf=0.2, `device="cuda"`) runs on the full frame every frame.
2. Optional custom forklift model (class-id offset +1000; "forklift" isn't a COCO class) runs on
   a downscaled copy every
   `HEAVY_MODEL_INTERVAL_FRAMES`th frame, rescaled back and merged in, cached between heavy frames.
   Note: `DETECTION_DOWNSCALE` is applied **only** to this heavy model, deliberately *not* to the
   main person/vehicle detector — downscaling the main detector previously caused small/distant
   people to be missed (fixed in commit `2ad6275`).
3. `_dedup_vehicle_detections`: class-agnostic NMS (IoU 0.5) + a second custom containment-suppression
   pass (`_suppress_contained_boxes`, threshold 0.7, based on intersection-over-smaller-box-area
   rather than IoU), restricted to vehicle-kind boxes — fixes forklift false positives from
   overlapping body/mast boxes with low IoU but high containment (commit `7bb76df`).
   Then `_filter_person_shadows` (Detection Settings "Ignore human shadows", default on): a
   "person" box touching another person box is dropped if it's only floor + darkened floor
   (hue-matched against a ring of floor around it, `SHADOW_*` constants) -- the person's shadow,
   which the detector often boxes as a second person. Kept if its neighbour is shadow-like too.
4. Tracking via `sv.ByteTrack`, with `track_activation_threshold` explicitly lowered to
   `max(0.05, detection_conf - 0.1)` — ByteTrack's default silently drops any detection scoring
   between 0.2 and 0.35 before it can become a track, which is exactly the confidence band typical
   for distant/occluded people (also part of commit `2ad6275`).
5. Classes used: COCO `person`, plus configured `vehicle_class_names = ["car","truck","bus",
   "motorcycle","forklift"]`; anything else is `kind="other"` and dropped.
6. Zone rules (`ZoneRules` in `app/config.py`): `exclusion, speed_limit_kmh, ppe_required,
   pedestrian_vehicle_separation, separation_min_distance_m, applies_to, time_restriction_enabled,
   from_time?, to_time?`. `ZoneRules.is_active_at(ts)` checks whether "now" falls in
   `[from_time, to_time]` (HH:MM local time), supporting overnight wraparound (e.g. 22:00→06:00 when
   `from > to`). `_apply_rules` checks this before evaluating exclusion/speed/PPE and before the
   separation-breach pass — a time-windowed rule outside its window is fully skipped (no alert, no
   event), whichever type of rule it is.
7. Speed: per-track history of ground points trimmed to the last `speed_window_s` (1.5 s; a sample
   identical to the previous one is skipped -- that's the forklift model's reused cached box),
   mapped to ground metres via `CalibrationConfig.ground_points` (with a 4-point calibration,
   perspective-correct anywhere in the frame; points at/above the horizon fall back to the flat
   scale; otherwise pixel × `meters_per_pixel` = 1 / active `pixels_per_meter`, default
   placeholder 0.02 m/px if uncalibrated), then a Theil-Sen velocity (median of all pairwise
   velocities, `_speed_kmh`), so box jitter and jumps (main vs forklift detector boxes differ in
   size) don't drag it up. Only reported once samples span 70% of the window (≥3 samples). Separation distance uses `CalibrationConfig.distance_m` the same way.
   Stop-required zones (vehicles only, whatever the zone's applies_to): "stopped" = ground point stayed within `STOP_MAX_DRIFT_M` (0.5 m) of one
   spot for `stop_min_seconds` (position, not per-frame speed, so a jittery box doesn't reset it).
8. PPE: dedicated `ppe_model.pt` if present (vest-term class-name matching) -- a "Vest" hit passes, a
   "no-vest" class fails, and *no vest found* (the norm for small distant people, which the model
   can't resolve) falls through to an HSV colour heuristic (site rule: a small patch -- ≥5 px -- of
   yellow/orange/purple in the person crop counts as hi-vis, judged per hue band: lime/yellow
   hue 22-62 with low S/V floors (the site's fluoro lime vests peak at hue ~50-54, often pale in
   shade), orange/red/purple only at fluoro-strength S ≥ 170 because skin and brown shoes share that
   hue -- the old single-pixel S/V ≥ 60 rule passed anyone with a visible face; see `HIVIS_*`
   constants; the per-band saturation floors and pixel count come from Detection Settings'
   hi-vis sensitivity fields via `EngineConfig.hivis_*`; the whole box counts (the site has no
   yellow floor lines; yellow seen in event snapshots is the drawn box); bright red (`HIVIS_RED_*`: fluoro orange
   through the magenta-cast cameras) also counts as orange; regression crops of real vested
   people that must pass live in `scripts/fixtures/hivis/`), which is also used outright when no model is loaded. A track once seen in hi-vis stays compliant
   for the rest of its life. Throttled/cached like the
   heavy models, and only reported missing after `ppe_min_failed_checks` (default 4) separate
   checks fail in a row. `missing_ppe` events carry `hivis_pixels` (per-band counts) +
   `hivis_min_pixels` in `raw_payload`, shown in the Coaching Workbench detail.
   Reflective stripes (`_reflective_stripe_pixels`, Detection Settings "Accept reflective stripes
   as hi-vis", default on): a dark jacket with white/silver tape also passes -- colourless, bright
   pixels much brighter than the torso's median, in the torso band (`STRIPE_*` constants),
   excluding floor-coloured pixels (shared `_sample_box_and_floor` with the shadow filter), on at
   least `stripe_min_fraction` = 0.1·(1 − stripe sensitivity) of the band. Counts land in
   `hivis_pixels.stripe`/`stripe_needed`.

Zones/calibration are loaded per-camera from the DB via `config_loader.load_zones_from_db`/
`load_calibration_from_db`, called once in `VisionEngine.refresh_from_db()` at worker start.

### Zone-only camera view

`EngineConfig.restrict_to_zone_id` (set from `Camera.restricted_zone_id` in
`camera_manager._CameraWorker._build_engine`) restricts **detection only** to a single zone — the
live view stays full-frame. In `VisionEngine.process_frame`, right after the frame is resized to
`FRAME_SIZE`, the target zone's polygon is used to mask out everything else (`cv2.fillPoly` +
`bitwise_and`) and that masked copy is cropped to the polygon's bounding box (`cv2.boundingRect`)
into a separate `detect_frame`, fed to the detector instead of the full frame — so nothing outside
the zone is ever detected, not just filtered out afterwards. `annotated` (what's streamed/
snapshotted/used for the heatmap) is a copy of the *original, unmasked, uncropped* frame, so the
user can still see the whole camera view live; only the area outside the zone never gets a
box/alert drawn on it, since nothing was ever detected there. Detections coming back from
`detect_frame` are in that crop's coordinate space; right after the main+forklift detections are
merged/deduped (and before `tracker.update_with_detections`), they're shifted back to full-frame
coordinates by `self._restrict_offset` — from that point on (tracking, zone membership,
drawing, `_apply_rules`), everything operates in the same full-frame space as an unrestricted
camera, with no separate "restricted zone polygons" needed anywhere. `VisionEngine.
_recompute_restriction()` (called on load and on every `refresh_from_db()`) precomputes just the
crop offset/size — falls back to normal full-frame behaviour (detection included) if the configured
zone id doesn't match any currently-loaded zone (e.g. it was deleted). `VisionEngine.
output_frame_size` always equals `config.frame_size` now (never a cropped size); `camera_manager`
still reads it (rather than `engine.config.frame_size` directly) for the Usage/Violations Heatmap
grid mapping, which is now always in full-frame space regardless of restriction. Zone Studio and
Calibration Tool are unaffected either way — their camera snapshot (`GET /api/camera/snapshot`) is
captured from the full unrestricted frame *before* `VisionEngine.process_frame` runs, so you can
always see and edit the full camera view (including picking which zone to restrict to, via the Crop
icon next to a zone in Zone Studio's "Existing zones on this camera" list) regardless of the live
detection restriction.

### Fisheye camera de-warping

A `source_type="fisheye"` camera connects exactly like an "ip" camera (same protocol/ip/port/
stream_path/credentials) but its raw frame is a circular (modelled as elliptical) fisheye image.
`_CameraWorker._run()` in `camera_manager.py`, right after `cap.read()` and before the existing
resize-to-`FRAME_SIZE` step: (1) JPEG-encodes the still-circular raw frame into
`worker.last_fisheye_raw_jpeg` (served by `GET /api/camera/snapshot-raw`, consumed only by the
Fisheye Setup page), then (2) if the camera has been calibrated (`fisheye_center_x`/`radius_x` not
null), reassigns `frame` to the output of `cv2.remap()` using lookup maps from
`_build_fisheye_maps()`, built once per worker (lazily, on first frame, then cached in
`worker._fisheye_maps`) directly at `FRAME_SIZE` (960×540). Everything downstream — the snapshot
endpoint, `VisionEngine.process_frame`, zones, calibration, `/ws/stream/{id}` — is completely
unaware a dewarp happened; it just sees a normal rectangular frame, which is what makes zones/
detection/live-view "just work" on a fisheye camera once calibrated.

`_build_fisheye_maps` performs a **rectilinear** correction (the same approach as the `defisheye`
Python library), not a polar/panorama unwrap: it treats the calibrated ellipse edge as the point
where the lens reaches 90° off its optical axis (`FISHEYE_SRC_THETA_MAX`, a ~180° circular fisheye,
the norm for this kind of lens) and derives a per-axis source focal length
`fx_src = fisheye_radius_x*src_w / (π/2)` (same for `fy_src`). For every output pixel it computes
the ray angle off-axis (`theta`) and azimuth (`phi`) a standard pinhole camera would see, then
samples the source at `r_src = f_src * theta` along that azimuth (the equidistant "f-theta" fisheye
model) — i.e. it straightens barrel curvature into a normal flat view, rather than unrolling the
disk into a 360° strip. A rectilinear projection can't represent a full 180° hemisphere (the math
diverges at 90° off-axis), so the output field of view is always kept below that, controlled by
`fisheye_inner_radius` (repurposed as a 0-1 "zoom" knob, not a literal geometric inner-radius
exclusion): 0 → `FISHEYE_OUT_HFOV_MIN_DEG` (70°, tightest/least-curved crop), 1 →
`FISHEYE_OUT_HFOV_MAX_DEG` (150°, widest view with more residual stretching near the edges). An
uncalibrated fisheye camera (no `fisheye_radius_x` set) is streamed/detected-on unmodified (still
circular) until calibrated. Worker restart (via the existing `on_camera_changed` hook, triggered by
any camera PUT) is what picks up a new calibration — there's no hot-reload.

#### Fisheye views (split one fisheye into several cameras)

The whole-lens de-warp above is of limited use for a ceiling-mounted fisheye (looking straight
down, everything near the lens edge -- aisles, walls, people -- gets stretched). The main use is
instead **fisheye views** (`app/fisheye.py`): `source_type="fisheye_view"` camera rows with
`fisheye_parent_id` → the physical `"fisheye"` camera (a plain int, *not* a ForeignKey, because SQL
Server rejects self-referencing cascades -- `crud.delete_camera` deletes a parent's views itself and
returns every deleted id) plus `view_direction_deg` (0 = top of the raw image, clockwise),
`view_tilt_deg` (0 = straight down, 90 = horizon) and `view_fov_deg`. Each view is a virtual
pinhole camera at the lens centre, aimed by those angles and flattened on its own with the
equidistant 180° model (`fisheye.build_view_maps`), output at `FRAME_SIZE` -- so it behaves exactly
like a normal camera everywhere else (its own zones, calibration, detection, Live Monitor tile,
events). Defaults: 4 views at directions 315/45/135/225 (the raw image's diagonals), tilt 55°,
FOV 95°.

A fisheye camera and all its views share **one** connection via `camera_manager._SharedCapture`
(ref-counted `_acquire_capture`/`_release_capture`, started by whichever worker needs it first),
so 4 views = 1 RTSP stream, 1 decode. `_CameraWorker._frames()` yields (frame, arrival time)
from that (every camera type reads through one); `_dewarp()` applies the whole-lens or per-view remap (tables built on
the first frame); `_process_frame()` is the detect/stream/persist step. The raw circular JPEG
(`GET /api/camera/snapshot-raw`) comes from the shared capture, so it's available while the
camera *or any of its views* is running. `on_camera_changed` on a fisheye parent also restarts its
views (they use its circle calibration) and force-reconnects the shared capture. A view whose
parent has no saved circle auto-detects it (`fisheye.detect_lens_circle`, fits an ellipse to the
bright lens image against the black surround; if the frame corners aren't black -- a "full-frame"
stream that crops the circle, e.g. camera BS in 3840×2160 -- it returns a round circle of radius
half the diagonal instead, since a frame-filling ellipse bends every view).

API: `GET|PUT /api/cameras/{id}/fisheye-views` (PUT replaces the whole set: listed ids updated,
new ones created, the rest deleted; the first time views are created on an enabled parent, the
parent is disabled so alerts aren't raised twice), `POST /api/cameras/{id}/fisheye/detect-circle`
(returns the detected circle, doesn't save), `GET /api/camera/fisheye-view-preview?camera_id=&
direction=&tilt=&fov=[&cx&cy&rx&ry]` (640×360 JPEG of one view from the latest raw frame).

The frontend's `pages/FisheyeSetup.tsx` (route `/admin/fisheye`, nav icon `Aperture`): (1) lens
circle -- raw snapshot at its *native* resolution (no aspect stretch, which would distort the
ellipse), Auto-detect button or drag a box (corner-resize, move), with coloured spokes showing
where each view points; (2) views -- one card per view with name, live server-rendered preview
(debounced) and Direction/Tilt/Zoom sliders, "Default 4 views", "Add view" (max 8). "Save views"
saves an edited circle first (`PUT /api/cameras/{id}`), then the views.

### Alerting

**Separation exemptions** (`_apply_rules` pass 3, `_is_separated`): besides drivers in a cab,
walkway zones and stationary vehicles, a person/vehicle pair within distance is not a breach if
(a) the straight floor line between their ground points crosses a zone with `rule_barrier`
("Barrier / obstruction", system zone type seeded) with neither end inside it
(`_segment_crosses_polygon`), or (b) Detection Settings "Detect obstructions as accepted
separation" (`separation_ignore_obstructed`, **default off**) is on and an unbroken run of that
line isn't floor (`_is_floor_line_obstructed`: floor sampled just below each ground point, tracked
boxes skipped, `OBSTRUCTION_*` constants). (b) can be fooled by items between the camera and the
pair, so (a) is the reliable option.

`_apply_rules` returns raw event dicts (`type: exclusion|speeding|missing_ppe|separation_breach`
+ type-specific fields). `risk.score_event()` converts this to a human `policy_type` string + a
1-10 `risk_score` (exclusion=7 fixed, missing_ppe=5 fixed, speeding/separation scaled by how far
over threshold). `crud.create_event` persists it; camera_manager builds an alert payload
(`crud.to_alert_payload`) and pushes it onto the shared queue; `main.py`'s `_pump_alerts` task
broadcasts it live to every `/ws/alerts` client. **There is no automatic email/webhook
notification** — email (`app/email_service.py`, Azure Communication Services) is only sent
on-demand via `POST /api/events/{id}/email` from the Coaching Workbench UI.

### Auth (`app/auth.py`)

Custom DB-backed bearer-token sessions — no JWT/OAuth. Passwords: `hashlib.pbkdf2_hmac("sha256",
..., iterations=260_000)` + random 16-byte salt, verified with `secrets.compare_digest`. Login
issues a random 32-byte token stored in `UserSession` (no expiry, no cleanup job — sessions are
forever until explicit logout/deletion). `auth.require_admin` checks `Role.is_system`. **RBAC is
page-based and frontend-enforced only** — `Role.pages` gates which routes the SPA shows/allows; the
backend itself only distinguishes "any authenticated user" vs "admin" (`/api/users`, `/api/roles`).
No rate limiting, no lockout, no CSRF (pure bearer-token API, no cookies).

### Config (`app/settings.py`, `app/config.py`, `app/database.py`)

- `SECURITYCAM_DATABASE_URL` env var overrides the DB connection string; default is a hardcoded SQL
  Server ODBC connection string (`Driver={ODBC Driver 17 for SQL Server}`,
  `Server=PGLHAM-ITLT03I\SQLEXPRESS1`, `Trusted_Connection=yes`, `Database=SecurityCamera`).
- CORS is a hardcoded allow-list in `main.py`: `http://localhost:5173` / `:5174` only. Add any
  production frontend origin here.
- `app/config.py` (name is misleading) holds the vision-engine dataclasses (`ZoneRules, Zone,
  CalibrationConfig, EngineConfig`) — detector paths, confidence/NMS/containment thresholds,
  `device="cuda"` hardcoded, frame size, downscale/throttle factors, `vehicle_class_names`.
- No `.env`/dotenv loading anywhere in the backend.

### Deployment / production (`build-release.ps1`, `deploy/`)

- **Build**: `powershell -ExecutionPolicy Bypass -File .\build-release.ps1` → `release\APL-SecurityMonitor-<yyyy.MM.dd>-<sha>[-dirty].zip`
  (backend `app/`, built frontend as `backend/static/` served by FastAPI on the same port, weights
  `yolov8s.pt` + `models/{ppe,forklift}_model.pt`, the `deploy/*.ps1` scripts). A dirty working
  tree adds `-dirty` to the name -- commit first. Zip paths use backslashes (PowerShell 5.1
  `Compress-Archive`); `Expand-Archive` handles that fine.
- **Upgrade in place**: `deploy/update-release.ps1 -ReleaseZip <zip> -InstallDir <folder with config.ps1>`
  -- stops the "APL Security Monitor" scheduled task, moves `backend/app` + `backend/static` +
  `backend/models` (custom weights) aside as `.bak-<stamp>`, copies the new ones in, restarts,
  health-checks `GET /api/health`, rolls back automatically on failure. Keeps `venv`, `data`,
  `config.ps1`. (Before 2026-10-23 it skipped `models`, so servers kept their first-install weights.)
  The health check doesn't notice a custom model failing to load -- check `logs\server.log`.
- **Production DB connection string** is NOT in the code: `start-server.ps1` builds it from the
  install folder's `config.ps1` (`$SqlServer`, `$SqlDatabase`, `$SqlUsername`/`$SqlPassword` or
  Windows auth as SYSTEM) via `sql-connection.ps1` and passes it in `SECURITYCAM_DATABASE_URL`.
  **Hazard**: if the app is started any other way (e.g. bare `uvicorn`), `settings.py` silently falls
  back to the hardcoded dev server `PGLHAM-ITLT03I\SQLEXPRESS1` -- which is the developer's laptop.
  Removing that fallback (fail loudly) was proposed but not done. See `CHANGELOG.md` for the open
  "production DB has no tables" investigation.

### ⚠ Known security issues (flag before touching, don't silently "fix" without confirming with the user)

- The Azure Communication Services key used to be hardcoded in `settings.py` (removed 2026-11-26; it
  remains in the old Azure DevOps git history, so **rotate it**). It now comes only from the
  `AzureCommunicationServiceConnectionString` env var; unset = email feature disabled.
- `crud.seed_default_admin` seeds `admin` with the password from `SECURITYCAM_ADMIN_PASSWORD`, or a random one printed to
  the log once. Existing databases keep their old admin password -- rotate it.

---

# FRONTEND (`frontend/`)

## Stack

React 19, TypeScript ~6.0, Vite 5 (`@vitejs/plugin-react`), `react-router-dom` v7 (`BrowserRouter`,
all routes statically imported in `src/App.tsx`), Tailwind CSS 3 for styling, `lucide-react` for
icons, `recharts` v3 for the Analytics charts only. No global state library — plain
`useState`/`useEffect` per page, plus one `AuthContext` (`src/hooks/useAuth.tsx`). No data-fetching
library (no react-query/swr) — hand-rolled axios calls, polling, and WebSockets. No test runner
configured at all (no vitest/jest).

## Commands (`frontend/package.json`)

```bash
npm run dev       # vite dev server
npm run build     # tsc -b (typecheck) && vite build
npm run preview   # preview a production build
npm run lint      # oxlint (NOT eslint — no eslint config exists)
```

There is no separate `typecheck` script — type errors surface via `npm run build`. There is no
`test` script — no test tooling exists in this frontend.

## Architecture

### Routing & auth guards (`src/App.tsx`)

Single route tree, no code-splitting. Guards: `RequireAuth` (redirect to `/login` if not
authenticated), `RequireAdmin` (checks `role.is_system`), `RedirectIfAuthed` (keeps logged-in users
off `/login`). Non-admin roles get the sidebar nav filtered by `role.pages` against the
`PAGE_KEYS`/`PAGE_LABELS` constants in `src/types/index.ts`; `/admin/users` and `/admin/roles` are
never grantable via `pages` — always admin-only.

### Pages (`src/pages/`, one per route)

| File | Route | Purpose |
|---|---|---|
| `LiveMonitor.tsx` | `/` | Grid of live camera tiles (WebSocket video), per-tile status polling + restart, fullscreen toggle, floating alert toasts. Filters to `camera.is_enabled` cameras only. |
| `Cameras.tsx` | `/admin/cameras` | CRUD for camera registration (IP/RTSP, bulk "4-lens quad" add, fisheye, or server webcam); enable/disable, restart, status pill. `fisheye_view` rows show "View of fisheye camera …" and their settings icon opens the parent's Fisheye Setup. No edit form -- only add/toggle/restart/delete. |
| `ZoneTypes.tsx` | `/admin/zone-types` | CRUD for reusable zone-rule presets (exclusion/PPE/separation/speed/time-window). |
| `ZoneStudio.tsx` | `/admin/zones` | Canvas polygon editor over a camera snapshot to draw/save per-camera zones + rules (seeded from a Zone Type, then overridable). Each zone in the "existing zones" list has a Crop-icon toggle to restrict that camera's whole view + detection to just that zone (`PUT /api/cameras/{id}` with `restricted_zone_id`) — see "Zone-only camera view" above. |
| `CalibrationTool.tsx` | `/admin/calibration` | Canvas line-draw tool over a camera snapshot to compute `pixels_per_meter` from a known real-world reference distance; multiple calibrations per camera, one "active". |
| `FisheyeSetup.tsx` | `/admin/fisheye` | For `source_type="fisheye"` cameras: mark the lens circle (auto-detect or drag) and split the camera into named virtual views (`fisheye_view` cameras) with direction/tilt/zoom and live previews -- see "Fisheye views" above. |
| `CoachingWorkbench.tsx` | `/coaching` | Event/incident review queue (All/To Review/Coached -- no Dismissed tab, dismissing deletes), per-card hover **Dismiss** button, Ctrl/Cmd+click toggle and Shift+click range multi-select with a top-right "N selected · Clear · Dismiss N" bar (`POST /api/events/bulk-status`, `window.confirm` first; Esc or tab change clears). Cards are `div role="button"` (not `<button>`) so the Dismiss button can nest. Detail modal: snapshot, raw payload incl. track ids/speed/distance, comments, status transitions, "email incident". |
| `Analytics.tsx` | `/analytics` | Analytics & Reports (sidebar Reports section): just renders `components/IncidentBreakdown.tsx` -- shared filters + all incident/coaching/speeding/activity charts. |
| `UsageHeatmap.tsx` | `/heatmap/usage` | Wraps shared `HeatmapView` for object-dwell heatmaps. |
| `ViolationsHeatmap.tsx` | `/heatmap/violations` | Wraps shared `HeatmapView` for rule-violation location heatmaps. |
| `LoginReport.tsx` | `/reports/logins` | Sidebar "Reports" section. Who logged in when (user + date-range filters, IP). Grantable page key. |
| `Login.tsx` | `/login` | Auth form, APL-branded. |
| `UserManagement.tsx` | `/admin/users` | Admin-only: CRUD users, assign role, reset password. |
| `RoleManagement.tsx` | `/admin/roles` | Admin-only: CRUD custom roles with a checkbox matrix over `PAGE_KEYS`. |

### API client & config

- `src/lib/config.ts`: `API_BASE_URL`/`WS_BASE_URL` from `import.meta.env.VITE_API_BASE_URL`
  (default `http://localhost:8000`). No Vite dev-server proxy — the SPA talks to the backend's
  absolute URL directly, so CORS must be correct backend-side (see backend CORS section above).
- `src/lib/api.ts`: axios instance; request interceptor attaches
  `Authorization: Bearer <token>` from `localStorage["securitycam_token"]`; response interceptor
  clears the token and hard-redirects to `/login` on any 401 (except the login call itself).
- `src/lib/ws.ts`: `buildWsUrl(path)` appends the token as a `?token=` query param (WS can't carry
  headers) — matches the backend's `/ws/*` token-in-query auth.

### Live streaming (`src/hooks/useCameraStream.ts`)

Not MJPEG-over-HTTP, not polling — a WebSocket to `/ws/stream/{cameraId}` with
`binaryType = "blob"`; each `onmessage` blob → `URL.createObjectURL` → set as `<img src>` (previous
object URL revoked). Auto-reconnects after 3000ms on close/error. Camera *status* (as opposed to the
frame feed) is polled separately via `GET /api/cameras/:id/status` (every 3s on LiveMonitor, every
5s on the Cameras admin page) — not pushed over the socket. Alerts arrive separately via
`useAlertToasts.ts` listening on `/ws/alerts`.

### Zone / calibration editors

`ZoneStudio.tsx`: fetches `GET /api/camera/snapshot?camera_id=` (retries up to 5× at 1.5s if the
worker hasn't produced a frame yet) as a fixed 960×540 canvas background (matches backend
`FRAME_SIZE` — coordinates are shared 1:1, no rescale math needed against the detector). Click adds
a polygon point; clicking the first (highlighted) point closes the polygon at ≥3 points; drag moves
a point; right-click deletes the nearest point. A "zone rule" =
`{applies_to, rule_exclusion, rule_ppe, rule_pedestrian_vehicle_separation (+ separation_min_distance_m),
max_speed_kmh?, time_restriction_enabled + from_time/to_time}` — selecting a Zone Type pre-fills
these via `rulesFromType`, then they're freely overridable before save.

`CalibrationTool.tsx`: same snapshot-canvas approach. Method "Rectangle (4 points)" (default):
click 4 floor corners in order + both side lengths; "Line (2 points)": single draggable line,
`pixels_per_meter = pixelDistance / realWorldMeters`.

### Key types (`src/types/index.ts` — mirrors `backend/app/schemas.py`/`models.py`, keep in sync)

```ts
type Point = [number, number];
type CameraSourceType = "ip" | "webcam" | "fisheye" | "fisheye_view";
type CameraProtocol = "rtsp" | "http" | "https";
type CameraStatus = "starting" | "connected" | "reconnecting" | "stopped" | "error";
type AppliesTo = "person" | "vehicle" | "both";
type EventStatus = "to_review" | "coached" | "dismissed";

interface Camera {
  id: number; name: string; source_type: CameraSourceType;
  protocol: CameraProtocol | null; ip: string | null; port: number | null;
  stream_path: string | null; device_index: number | null;
  is_enabled: boolean; username: string | null; // password never returned to the client
  // fisheye de-warp calibration (ratios 0-1), null until calibrated -- see backend's Fisheye
  // camera de-warping section
  fisheye_center_x: number | null; fisheye_center_y: number | null;
  fisheye_radius_x: number | null; fisheye_radius_y: number | null;
  fisheye_inner_radius: number | null;
  restricted_zone_id: number | null; // set -> view+detection restricted to this one zone
  // fisheye_view only: parent fisheye camera + virtual camera aim (degrees)
  fisheye_parent_id: number | null;
  view_direction_deg: number | null; view_tilt_deg: number | null; view_fov_deg: number | null;
}

interface Zone {
  id: number; camera_id: number; zone_type_id: number | null;
  name: string; polygon_points: Point[];
  applies_to: AppliesTo; max_speed_kmh: number | null;
  rule_exclusion: boolean; rule_ppe: boolean; rule_pedestrian_vehicle_separation: boolean;
  separation_min_distance_m: number;
  time_restriction_enabled: boolean; from_time: string | null; to_time: string | null; // "HH:MM"
}

interface ZoneType extends /* same rule shape, "default_" prefixed */ {} {
  id: number; name: string; description: string | null; is_system: boolean;
}

interface Calibration {
  id: number; camera_id: number; name: string;
  line_points: [Point, Point]; real_world_meters: number; pixels_per_meter: number; is_active: boolean;
}

interface Event {
  id: number; camera_id: number | null; zone_id: number | null; zone_name: string;
  policy_type: string; risk_score: number; // 1-10, only "confidence-like" value shown in UI
  track_id: number | null; person_track_id: number | null; vehicle_track_id: number | null;
  raw_payload: Record<string, unknown>; timestamp: string; status: EventStatus; has_snapshot: boolean;
}

interface Role { id: number; name: string; pages: string[]; is_system: boolean; }
interface User { id: number; username: string; role_id: number; is_system: boolean; }
```

Note: there is **no detector confidence score** anywhere in the frontend data model or UI — only
`risk_score` (a backend-computed policy severity, not a detection confidence) is displayed
(`RISK_COLOR` helpers in `LiveMonitor.tsx`/`CoachingWorkbench.tsx`: red ≥8, amber ≥5, else neutral).
`CoachingWorkbench.tsx` does show `track_id`/`person_track_id`/`vehicle_track_id` individually in the
event detail modal, but does no client-side dedup — it trusts whatever the backend/tracker assigns.

### Branding ("APL Window Solutions" brand guide)

- Tailwind palette in `tailwind.config.js`: `apl-midnight` (#131729, primary dark bg), `apl-sunset`
  (#f07864, the accent/interactive color used for buttons/active-nav/focus rings throughout), plus
  `apl-rock, apl-estuary, apl-sea-shell, apl-sand, apl-seaweed, apl-shipwreck, apl-marine-blue,
  apl-driftwood, apl-golden-dusk, apl-tussock, apl-sky-blue`.
- Fonts: body = Inter (self-hosted variable TTF in `frontend/public/brand/fonts/`, `@font-face` in
  `index.css`); display/headline = Fraunces (Google Fonts) — explicitly documented as a **substitute**
  for the brand guide's real headline font "Span" (Adobe Fonts-exclusive, unlicensed here).
- Logos: `frontend/public/brand/apl-logo-dark-bg.svg` (sidebar/login, with an `onError` fallback to
  a `ShieldAlert` icon badge), `apl-logo-white.svg` (favicon).
- Dark theme only (`color-scheme: dark`, `apl-midnight` background everywhere). Custom component
  classes (`dm-card, dm-input, dm-label, dm-btn-primary, dm-btn-secondary, dm-pill*`) are defined via
  `@layer components` in `src/index.css` — prefer these over raw Tailwind utility soup in
  forms/cards/buttons to stay visually consistent, and pill-shaped buttons echo the brand guide's
  CTA style.
