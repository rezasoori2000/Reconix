"""CRUD operations for Camera, Zone (camera-scoped) and Calibration
(camera-scoped), including calibration's derived pixels_per_meter calc."""
import datetime
import os
import secrets
from math import hypot
from typing import List, Optional

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from . import auth, heatmap as heatmap_grid, models, risk, schemas


# ----------------------------------------------------------------- cameras

def create_camera(db: Session, camera_in: schemas.CameraCreate) -> models.Camera:
    camera = models.Camera(**camera_in.model_dump())
    db.add(camera)
    db.commit()
    db.refresh(camera)
    return camera


def get_camera(db: Session, camera_id: int) -> Optional[models.Camera]:
    return db.get(models.Camera, camera_id)


def get_cameras(db: Session) -> List[models.Camera]:
    return list(db.scalars(select(models.Camera)))


def update_camera(
    db: Session, camera: models.Camera, camera_in: schemas.CameraUpdate
) -> models.Camera:
    for field, value in camera_in.model_dump(exclude_unset=True).items():
        setattr(camera, field, value)
    db.commit()
    db.refresh(camera)
    return camera


def delete_camera(db: Session, camera: models.Camera) -> List[int]:
    """Deletes the camera plus, for a fisheye camera, its virtual views
    (fisheye_parent_id is not a real FK, see models.Camera). Returns every
    deleted camera id so the caller can stop their workers."""
    deleted = [camera.id]
    for view in get_fisheye_views(db, camera.id):
        deleted.append(view.id)
        db.delete(view)
    db.delete(camera)
    db.commit()
    return deleted


def get_fisheye_views(db: Session, parent_id: int) -> List[models.Camera]:
    return list(db.scalars(
        select(models.Camera)
        .where(models.Camera.fisheye_parent_id == parent_id)
        .order_by(models.Camera.id)
    ))


def save_fisheye_views(
    db: Session, parent: models.Camera, views_in: List[schemas.FisheyeViewIn]
) -> tuple[List[models.Camera], List[int]]:
    """Makes `parent`'s views exactly `views_in`: updates the listed existing
    views, creates new ones, deletes the rest. Returns (views, deleted_ids)."""
    existing = {v.id: v for v in get_fisheye_views(db, parent.id)}
    kept: List[models.Camera] = []
    for v in views_in:
        view = existing.pop(v.id, None) if v.id is not None else None
        if view is None:
            view = models.Camera(
                source_type="fisheye_view", fisheye_parent_id=parent.id, is_enabled=True,
            )
            db.add(view)
        view.name = v.name
        view.view_direction_deg = v.direction_deg % 360
        view.view_tilt_deg = v.tilt_deg
        view.view_fov_deg = v.fov_deg
        kept.append(view)
    deleted = list(existing.keys())
    for view in existing.values():
        db.delete(view)
    db.commit()
    for view in kept:
        db.refresh(view)
    return kept, deleted


# ------------------------------------------------------ detection settings

def get_detection_settings(db: Session) -> models.DetectionSettings:
    """Singleton row (id=1); created with defaults on first access so the
    rest of the app never has to special-case a missing row."""
    settings = db.get(models.DetectionSettings, 1)
    if settings is None:
        settings = models.DetectionSettings(id=1)
        db.add(settings)
        db.commit()
        db.refresh(settings)
    return settings


def update_detection_settings(
    db: Session, settings: models.DetectionSettings, data: schemas.DetectionSettingsUpdate
) -> models.DetectionSettings:
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(settings, field, value)
    db.commit()
    db.refresh(settings)
    return settings


# -------------------------------------------------------------- zone types

def create_zone_type(db: Session, zt_in: schemas.ZoneTypeCreate) -> models.ZoneType:
    zone_type = models.ZoneType(**zt_in.model_dump(), is_system=False)
    db.add(zone_type)
    db.commit()
    db.refresh(zone_type)
    return zone_type


def get_zone_type(db: Session, zone_type_id: int) -> Optional[models.ZoneType]:
    return db.get(models.ZoneType, zone_type_id)


def get_zone_types(db: Session) -> List[models.ZoneType]:
    return list(db.scalars(select(models.ZoneType)))


def update_zone_type(
    db: Session, zone_type: models.ZoneType, zt_in: schemas.ZoneTypeUpdate
) -> models.ZoneType:
    for field, value in zt_in.model_dump(exclude_unset=True).items():
        setattr(zone_type, field, value)
    db.commit()
    db.refresh(zone_type)
    return zone_type


def delete_zone_type(db: Session, zone_type: models.ZoneType) -> None:
    db.delete(zone_type)
    db.commit()


_PEDESTRIAN_WALKWAY_TYPE = dict(
    name="Pedestrian Walkway",
    description="Marked walkway: people in it don't trigger forklift separation; vehicles may pass",
    applies_to="person", rule_pedestrian_walkway=True,
)
_BARRIER_TYPE = dict(
    name="Barrier / Obstruction",
    description="Racking, pallets or fixed bins: a person and forklift on opposite sides aren't a separation breach",
    applies_to="both", rule_barrier=True,
)


def seed_default_zone_types(db: Session) -> None:
    existing = get_zone_types(db)
    if existing:
        # Built-in types added in a later release still need to reach
        # existing databases. Matched by rule rather than name, since admins
        # can rename the built-in types.
        if not any(zt.rule_pedestrian_walkway for zt in existing):
            db.add(models.ZoneType(**_PEDESTRIAN_WALKWAY_TYPE, is_system=True))
            db.commit()
        if not any(zt.rule_barrier for zt in existing):
            db.add(models.ZoneType(**_BARRIER_TYPE, is_system=True))
            db.commit()
        return
    defaults = [
        dict(name="Pedestrian Exclusion", description="No pedestrian entry allowed",
             applies_to="person", rule_exclusion=True),
        dict(name="Vehicle/Forklift Exclusion", description="No vehicle/forklift entry allowed",
             applies_to="vehicle", rule_exclusion=True),
        dict(name="PPE Required", description="Hi-vis vest required for anyone in this zone",
             applies_to="person", rule_ppe=True),
        dict(name="Pedestrian/Forklift Separation", description="Minimum distance between people and vehicles",
             applies_to="both", rule_pedestrian_vehicle_separation=True, default_separation_min_distance_m=3.0),
        dict(name="Vehicle Speed Limit 10km/h", description="Forklift speed limit",
             applies_to="vehicle", default_max_speed_kmh=10.0),
        dict(name="Vehicle Speed Limit 15km/h", description="Truck/vehicle speed limit",
             applies_to="vehicle", default_max_speed_kmh=15.0),
        dict(name="Vehicle Stop Required", description="Vehicles must come to a stop before continuing",
             applies_to="vehicle", rule_stop_required=True, default_stop_min_seconds=1.0),
        _PEDESTRIAN_WALKWAY_TYPE,
    ]
    for d in defaults:
        db.add(models.ZoneType(**d, is_system=True))
    db.commit()


# ------------------------------------------------------------------- zones

def create_zone(db: Session, zone_in: schemas.ZoneCreate) -> models.Zone:
    """zone_in's rule fields are optional overrides; anything left unset is
    copied from its zone_type."""
    zone_type = get_zone_type(db, zone_in.zone_type_id)
    if zone_type is None:
        raise ValueError(f"zone_type_id {zone_in.zone_type_id} does not exist")

    data = zone_in.model_dump(exclude_unset=True, exclude={"zone_type_id"})
    resolved = {
        "camera_id": zone_in.camera_id,
        "zone_type_id": zone_in.zone_type_id,
        "name": zone_in.name,
        "polygon_points": zone_in.polygon_points,
        "applies_to": data.get("applies_to", zone_type.applies_to),
        "rule_exclusion": data.get("rule_exclusion", zone_type.rule_exclusion),
        "rule_ppe": data.get("rule_ppe", zone_type.rule_ppe),
        "rule_pedestrian_vehicle_separation": data.get(
            "rule_pedestrian_vehicle_separation", zone_type.rule_pedestrian_vehicle_separation
        ),
        "max_speed_kmh": data.get("max_speed_kmh", zone_type.default_max_speed_kmh),
        "separation_min_distance_m": data.get(
            "separation_min_distance_m", zone_type.default_separation_min_distance_m
        ),
        "rule_stop_required": data.get("rule_stop_required", zone_type.rule_stop_required),
        "stop_min_seconds": data.get("stop_min_seconds", zone_type.default_stop_min_seconds),
        "rule_pedestrian_walkway": data.get(
            "rule_pedestrian_walkway", zone_type.rule_pedestrian_walkway
        ),
        "rule_barrier": data.get("rule_barrier", zone_type.rule_barrier),
        "time_restriction_enabled": data.get(
            "time_restriction_enabled", zone_type.time_restriction_enabled
        ),
        "from_time": data.get("from_time", zone_type.default_from_time),
        "to_time": data.get("to_time", zone_type.default_to_time),
    }
    zone = models.Zone(**resolved)
    db.add(zone)
    db.commit()
    db.refresh(zone)
    return zone


def get_zone(db: Session, zone_id: int) -> Optional[models.Zone]:
    return db.get(models.Zone, zone_id)


def get_zones(db: Session, camera_id: Optional[int] = None) -> List[models.Zone]:
    stmt = select(models.Zone)
    if camera_id is not None:
        stmt = stmt.where(models.Zone.camera_id == camera_id)
    return list(db.scalars(stmt))


def update_zone(
    db: Session, zone: models.Zone, zone_in: schemas.ZoneUpdate
) -> models.Zone:
    for field, value in zone_in.model_dump(exclude_unset=True).items():
        setattr(zone, field, value)
    db.commit()
    db.refresh(zone)
    return zone


def delete_zone(db: Session, zone: models.Zone) -> None:
    db.query(models.Camera).filter(models.Camera.restricted_zone_id == zone.id).update(
        {models.Camera.restricted_zone_id: None}
    )
    db.delete(zone)
    db.commit()


# ------------------------------------------------------------- calibration

def _pixel_distance(points: List[List[float]]) -> float:
    # first segment: the reference line, or side 1->2 of a 4-point rectangle
    (x1, y1), (x2, y2) = points[0], points[1]
    return hypot(x2 - x1, y2 - y1)


def create_calibration(
    db: Session, cal_in: schemas.CalibrationCreate
) -> models.Calibration:
    pixels_per_meter = _pixel_distance(cal_in.line_points) / cal_in.real_world_meters
    calibration = models.Calibration(
        **cal_in.model_dump(), pixels_per_meter=pixels_per_meter, is_active=False
    )
    db.add(calibration)
    db.commit()
    db.refresh(calibration)
    return calibration


def get_calibration(db: Session, cal_id: int) -> Optional[models.Calibration]:
    return db.get(models.Calibration, cal_id)


def get_calibrations(db: Session, camera_id: Optional[int] = None) -> List[models.Calibration]:
    stmt = select(models.Calibration)
    if camera_id is not None:
        stmt = stmt.where(models.Calibration.camera_id == camera_id)
    return list(db.scalars(stmt))


def get_active_calibration(db: Session, camera_id: int) -> Optional[models.Calibration]:
    return db.scalar(
        select(models.Calibration).where(
            models.Calibration.camera_id == camera_id,
            models.Calibration.is_active == True,  # noqa: E712
        )
    )


def update_calibration(
    db: Session, calibration: models.Calibration, cal_in: schemas.CalibrationUpdate
) -> models.Calibration:
    updates = cal_in.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(calibration, field, value)
    if "line_points" in updates or "real_world_meters" in updates:
        calibration.pixels_per_meter = (
            _pixel_distance(calibration.line_points) / calibration.real_world_meters
        )
    db.commit()
    db.refresh(calibration)
    return calibration


def delete_calibration(db: Session, calibration: models.Calibration) -> None:
    db.delete(calibration)
    db.commit()


def activate_calibration(
    db: Session, calibration: models.Calibration
) -> models.Calibration:
    # only deactivate other calibrations for the SAME camera -- each camera
    # has its own independent active calibration.
    db.query(models.Calibration).filter(
        models.Calibration.camera_id == calibration.camera_id
    ).update({models.Calibration.is_active: False})
    calibration.is_active = True
    db.commit()
    db.refresh(calibration)
    return calibration


# -------------------------------------------------------------- roles/users

def create_role(db: Session, role_in: schemas.RoleCreate) -> models.Role:
    role = models.Role(**role_in.model_dump(), is_system=False)
    db.add(role)
    db.commit()
    db.refresh(role)
    return role


def record_login(db: Session, username: str, ip_address: Optional[str]) -> None:
    db.add(models.LoginRecord(
        username=username, logged_in_at=datetime.datetime.now(), ip_address=ip_address
    ))
    db.commit()


def get_login_records(
    db: Session,
    username: Optional[str] = None,
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    limit: int = 1000,
) -> List[models.LoginRecord]:
    L = models.LoginRecord
    stmt = select(L).order_by(L.logged_in_at.desc(), L.id.desc())
    if username:
        stmt = stmt.where(L.username == username)
    if date_from is not None:
        stmt = stmt.where(L.logged_in_at >= datetime.datetime.combine(date_from, datetime.time.min))
    if date_to is not None:  # inclusive: the whole of that day
        stmt = stmt.where(L.logged_in_at < datetime.datetime.combine(date_to + datetime.timedelta(days=1), datetime.time.min))
    return list(db.scalars(stmt.limit(limit)))


def get_login_summary(
    db: Session,
    username: Optional[str] = None,
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
) -> dict:
    """Logins per day (zero-filled; without dates: first login .. today) and per user."""
    records = get_login_records(db, username, date_from, date_to, limit=1_000_000)
    per_day: dict = {}
    per_user: dict = {}
    for r in records:
        d = r.logged_in_at.date()
        per_day[d] = per_day.get(d, 0) + 1
        per_user[r.username] = per_user.get(r.username, 0) + 1
    end = date_to or datetime.date.today()
    day = date_from or min(per_day, default=end)
    by_day = []
    while day <= end:
        by_day.append({"date": day.isoformat(), "count": per_day.get(day, 0)})
        day += datetime.timedelta(days=1)
    by_user = [{"username": u, "count": n} for u, n in sorted(per_user.items(), key=lambda kv: (-kv[1], kv[0]))]
    return {"by_day": by_day, "by_user": by_user}


def get_login_usernames(db: Session) -> List[str]:
    L = models.LoginRecord
    return list(db.scalars(select(L.username).distinct().order_by(L.username)))


def get_role(db: Session, role_id: int) -> Optional[models.Role]:
    return db.get(models.Role, role_id)


def get_roles(db: Session) -> List[models.Role]:
    return list(db.scalars(select(models.Role)))


def update_role(db: Session, role: models.Role, role_in: schemas.RoleUpdate) -> models.Role:
    for field, value in role_in.model_dump(exclude_unset=True).items():
        setattr(role, field, value)
    db.commit()
    db.refresh(role)
    return role


def get_users_by_role(db: Session, role_id: int) -> List[models.User]:
    return list(db.scalars(select(models.User).where(models.User.role_id == role_id)))


def delete_role(db: Session, role: models.Role) -> None:
    db.delete(role)
    db.commit()


def create_user(db: Session, user_in: schemas.UserCreate) -> models.User:
    password_hash, salt = auth.hash_password(user_in.password)
    user = models.User(
        username=user_in.username,
        password_hash=password_hash,
        password_salt=salt,
        role_id=user_in.role_id,
        is_system=False,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def get_user(db: Session, user_id: int) -> Optional[models.User]:
    return db.get(models.User, user_id)


def get_user_by_username(db: Session, username: str) -> Optional[models.User]:
    return db.scalar(select(models.User).where(models.User.username == username))


def get_users(db: Session) -> List[models.User]:
    return list(db.scalars(select(models.User)))


def update_user(db: Session, user: models.User, user_in: schemas.UserUpdate) -> models.User:
    """A rename carries the user's incident assignments and comment authorship
    (stored as plain usernames) over to the new name; login history keeps the
    name used at the time."""
    old_username = user.username
    for field, value in user_in.model_dump(exclude_unset=True).items():
        setattr(user, field, value)
    if user.username != old_username:
        db.execute(update(models.Event).where(models.Event.assigned_to == old_username)
                   .values(assigned_to=user.username))
        db.execute(update(models.EventComment).where(models.EventComment.author == old_username)
                   .values(author=user.username))
    db.commit()
    db.refresh(user)
    return user


def reset_password(db: Session, user: models.User, new_password: str) -> models.User:
    user.password_hash, user.password_salt = auth.hash_password(new_password)
    db.commit()
    db.refresh(user)
    return user


def delete_user(db: Session, user: models.User) -> None:
    db.delete(user)
    db.commit()


def seed_default_admin(db: Session) -> None:
    admin_role = db.scalar(select(models.Role).where(models.Role.is_system == True))  # noqa: E712
    if admin_role is None:
        admin_role = models.Role(name="Admin", pages=schemas.PAGE_KEYS, is_system=True)
        db.add(admin_role)
        db.commit()
        db.refresh(admin_role)

    if get_user_by_username(db, "admin") is None:
        # No default password in source: set SECURITYCAM_ADMIN_PASSWORD, or a random one is printed once.
        password = os.environ.get("SECURITYCAM_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
        if "SECURITYCAM_ADMIN_PASSWORD" not in os.environ:
            print(f"[seed] created user 'admin' with generated password: {password}")
        password_hash, salt = auth.hash_password(password)
        db.add(
            models.User(
                username="admin",
                password_hash=password_hash,
                password_salt=salt,
                role_id=admin_role.id,
                is_system=True,
            )
        )
        db.commit()


# ------------------------------------------------------------------ events

def create_event(db: Session, event: dict) -> models.Event:
    """Persists a raw vision_engine event dict, scoring it via risk.py."""
    policy_type, risk_score = risk.score_event(event)
    row = models.Event(
        camera_id=event.get("camera_id"),
        zone_id=int(event["zone_id"]) if event.get("zone_id") is not None else None,
        zone_name=event.get("zone_name", ""),
        policy_type=policy_type,
        risk_score=risk_score,
        track_id=event.get("track_id"),
        person_track_id=event.get("person_track_id"),
        vehicle_track_id=event.get("vehicle_track_id"),
        raw_payload=event,
        timestamp=datetime.datetime.fromtimestamp(event["timestamp"]),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def get_event(db: Session, event_id: int) -> Optional[models.Event]:
    return db.get(models.Event, event_id)


def event_order(sort: str) -> list:
    """ORDER BY for an event list sort key; ties (and the default) newest
    first, id last so paging is stable."""
    E = models.Event
    primary = {
        "date_asc": [E.timestamp.asc()],
        "risk_desc": [E.risk_score.desc()],
        "risk_asc": [E.risk_score.asc()],
        "zone": [E.zone_name.asc()],
        "rule": [E.policy_type.asc()],
    }.get(sort, [])
    return [*primary, E.timestamp.desc(), E.id.desc()]


def get_events(
    db: Session,
    status: Optional[str] = None,
    camera_id: Optional[int] = None,
    min_risk: Optional[int] = None,
    max_risk: Optional[int] = None,
    limit: int = 200,
    offset: int = 0,
    sort: str = "date_desc",
    assigned_to: Optional[str] = None,
) -> List[models.Event]:
    stmt = select(models.Event).order_by(*event_order(sort))
    if status is not None:
        stmt = stmt.where(models.Event.status == status)
    else:
        # Dismissing deletes an event, so "All" means every live event; never
        # surface a leftover row still marked dismissed.
        stmt = stmt.where(models.Event.status != "dismissed")
    if camera_id is not None:
        stmt = stmt.where(models.Event.camera_id == camera_id)
    if assigned_to is not None:
        stmt = stmt.where(models.Event.assigned_to == assigned_to)
    if min_risk is not None:
        stmt = stmt.where(models.Event.risk_score >= min_risk)
    if max_risk is not None:
        stmt = stmt.where(models.Event.risk_score <= max_risk)
    stmt = stmt.offset(offset).limit(limit)
    return list(db.scalars(stmt))


def get_assignable_usernames(db: Session) -> List[str]:
    """Users who can open the Coaching Workbench: admins, or a role granted /coaching."""
    rows = db.execute(select(models.User.username, models.Role).join(models.Role, models.Role.id == models.User.role_id))
    return sorted(u for u, role in rows if role.is_system or "/coaching" in (role.pages or []))


def count_assigned_to_review(db: Session, username: str) -> int:
    stmt = select(func.count()).select_from(models.Event).where(
        models.Event.assigned_to == username, models.Event.status == "to_review"
    )
    return db.scalar(stmt) or 0


def archive_coached_events(db: Session, days: int) -> int:
    """Coached incidents older than `days` (by incident time) -> "archived". 0 = never."""
    if days <= 0:
        return 0
    cutoff = datetime.datetime.now() - datetime.timedelta(days=days)
    result = db.execute(
        update(models.Event)
        .where(models.Event.status == "coached", models.Event.timestamp < cutoff)
        .values(status="archived")
    )
    db.commit()
    return result.rowcount or 0


def archived_event_ids_older_than(db: Session, days: int, limit: int) -> List[int]:
    """Archived incidents older than `days` (by incident time), due for deletion. 0 = never."""
    if days <= 0:
        return []
    cutoff = datetime.datetime.now() - datetime.timedelta(days=days)
    stmt = select(models.Event.id).where(
        models.Event.status == "archived", models.Event.timestamp < cutoff
    ).limit(limit)
    return list(db.scalars(stmt))


def get_event_camera_ids(db: Session) -> List[int]:
    stmt = select(models.Event.camera_id).where(models.Event.camera_id.is_not(None)).distinct()
    return list(db.scalars(stmt))


def update_event(
    db: Session, event: models.Event, status: Optional[str] = None, risk_score: Optional[int] = None
) -> models.Event:
    if status is not None:
        event.status = status
    if risk_score is not None:
        event.risk_score = risk_score
    db.commit()
    db.refresh(event)
    return event


def delete_events(db: Session, ids: list[int]) -> list[int]:
    """Hard-deletes events (and their comments). Returns the ids that
    actually existed, so the caller can remove their snapshot files."""
    existing = list(db.scalars(select(models.Event.id).where(models.Event.id.in_(ids))))
    if existing:
        # Comments removed explicitly rather than relying on the FK's ON DELETE
        # CASCADE, which older databases may not have been created with.
        db.execute(delete(models.EventComment).where(models.EventComment.event_id.in_(existing)))
        db.execute(delete(models.Event).where(models.Event.id.in_(existing)))
        db.commit()
    return existing


def bulk_update_event_status(db: Session, ids: list[int], status: str) -> int:
    result = db.execute(
        update(models.Event).where(models.Event.id.in_(ids)).values(status=status)
    )
    db.commit()
    return result.rowcount


def mark_event_has_snapshot(db: Session, event: models.Event) -> None:
    event.has_snapshot = True
    db.commit()


def create_comment(db: Session, event_id: int, text: str, author: str) -> models.EventComment:
    comment = models.EventComment(
        event_id=event_id, text=text, created_at=datetime.datetime.now(), author=author
    )
    db.add(comment)
    db.commit()
    db.refresh(comment)
    return comment


def get_comments(db: Session, event_id: int) -> List[models.EventComment]:
    stmt = (
        select(models.EventComment)
        .where(models.EventComment.event_id == event_id)
        .order_by(models.EventComment.created_at.asc())
    )
    return list(db.scalars(stmt))


def to_alert_payload(event: models.Event) -> dict:
    return {
        "event_id": event.id,
        "camera_id": event.camera_id,
        "zone_name": event.zone_name,
        "policy_type": event.policy_type,
        "risk_score": event.risk_score,
        "timestamp": event.timestamp.isoformat(),
    }


# ----------------------------------------------------------------- heatmap

def upsert_heatmap_counts(
    db: Session, camera_id: int, day: str, deltas: dict[tuple[str, int, int], int]
) -> None:
    """Adds `deltas` (keyed by (metric, grid_row, grid_col)) onto whatever
    is already stored for (camera_id, day, ...), creating rows as needed.
    Called periodically by each camera worker with the counts it has
    accumulated in memory since its last flush -- never with raw per-frame
    writes, so this stays cheap regardless of camera frame rate."""
    if not deltas:
        return
    existing = {
        (row.metric, row.grid_row, row.grid_col): row
        for row in db.scalars(
            select(models.HeatmapCell).where(
                models.HeatmapCell.camera_id == camera_id,
                models.HeatmapCell.day == day,
            )
        )
    }
    for (metric, grid_row, grid_col), delta in deltas.items():
        row = existing.get((metric, grid_row, grid_col))
        if row is None:
            db.add(models.HeatmapCell(
                camera_id=camera_id, day=day, metric=metric,
                grid_row=grid_row, grid_col=grid_col, count=delta,
            ))
        else:
            row.count += delta
    db.commit()


def get_heatmap_grid(
    db: Session, camera_id: int, metric: str, start_day: str, end_day: str
) -> list[list[int]]:
    """Returns a GRID_ROWS x GRID_COLS grid of summed counts for `metric` (or
    heatmap.USAGE_ALL = every object class) on
    this camera, across every day in [start_day, end_day] (inclusive,
    "YYYY-MM-DD" strings -- lexicographic comparison is correct for ISO
    dates)."""
    grid = [[0] * heatmap_grid.GRID_COLS for _ in range(heatmap_grid.GRID_ROWS)]
    if metric == heatmap_grid.USAGE_ALL:
        # Every object class summed -- anything that isn't a violation metric.
        metric_filter = ~models.HeatmapCell.metric.startswith(heatmap_grid.VIOLATION_METRIC_PREFIX)
    else:
        metric_filter = models.HeatmapCell.metric == metric
    rows = db.scalars(
        select(models.HeatmapCell).where(
            models.HeatmapCell.camera_id == camera_id,
            metric_filter,
            models.HeatmapCell.day >= start_day,
            models.HeatmapCell.day <= end_day,
        )
    )
    for row in rows:
        grid[row.grid_row][row.grid_col] += row.count
    return grid
