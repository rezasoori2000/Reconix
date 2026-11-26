"""Aggregation queries for the Analytics & Reports page. Aggregates in Python
rather than SQL GROUP BY -- event volume here is small and this avoids
cross-dialect SQL quirks (see crud.py's `== True` note for context)."""
import datetime
from collections import Counter, defaultdict
from typing import List, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import heatmap, models
from .camera_manager import TARGET_FPS


# ---------------------------------------------------------------- breakdowns
# Grouped by the vision engine's event type (raw_payload["type"]), not
# policy_type, which embeds values ("Speed Limit Exceeded (23 km/h)").
RULE_LABELS = {
    "exclusion": "Exclusion zone",
    "speeding": "Speeding",
    "missing_ppe": "Missing PPE",
    "separation_breach": "Separation breach",
    "failed_to_stop": "Failed to stop",
}


def rule_type(event: models.Event) -> str:
    return (event.raw_payload or {}).get("type") or "other"


def rule_label(rule: str) -> str:
    return RULE_LABELS.get(rule, rule.replace("_", " ").title())


def _events(
    db: Session,
    date_from: Optional[datetime.date],
    date_to: Optional[datetime.date],
    camera_id: Optional[int] = None,
    rule: Optional[str] = None,
) -> List[models.Event]:
    """Live (not dismissed) events in an inclusive date range."""
    E = models.Event
    stmt = select(E).where(E.status != "dismissed")
    if date_from is not None:
        stmt = stmt.where(E.timestamp >= datetime.datetime.combine(date_from, datetime.time.min))
    if date_to is not None:
        end = datetime.datetime.combine(date_to + datetime.timedelta(days=1), datetime.time.min)
        stmt = stmt.where(E.timestamp < end)
    if camera_id is not None:
        stmt = stmt.where(E.camera_id == camera_id)
    return [e for e in db.scalars(stmt) if rule is None or rule_type(e) == rule]


def incidents_by_rule_type(db: Session, date_from=None, date_to=None, camera_id=None) -> List[dict]:
    counts = Counter(rule_type(e) for e in _events(db, date_from, date_to, camera_id))
    return [
        {"rule_type": r, "label": rule_label(r), "count": n} for r, n in counts.most_common()
    ]


def _stacked_by(events, key_of, name_of) -> List[dict]:
    """Groups events by key_of(event), counting each group's rule types.
    [{key, name, total, counts: {rule_type: n}}], biggest group first."""
    groups: dict = {}
    for e in events:
        k = key_of(e)
        g = groups.setdefault(k, {"key": k, "name": name_of(e), "total": 0, "counts": Counter()})
        g["total"] += 1
        g["counts"][rule_type(e)] += 1
    return [
        {**g, "counts": dict(g["counts"])}
        for g in sorted(groups.values(), key=lambda g: (-g["total"], str(g["name"])))
    ]


def incidents_by_camera(db: Session, date_from=None, date_to=None, rule=None) -> List[dict]:
    names = {c.id: c.name for c in db.scalars(select(models.Camera))}
    events = [e for e in _events(db, date_from, date_to, rule=rule) if e.camera_id is not None]
    return _stacked_by(
        events, lambda e: e.camera_id, lambda e: names.get(e.camera_id, f"Camera {e.camera_id} (deleted)")
    )


def top_zones(db: Session, date_from=None, date_to=None, camera_id=None, rule=None, limit: int = 10) -> List[dict]:
    """Zones with the most incidents. Zone names repeat across cameras, so a
    zone is (camera, zone id -- or name once the zone is deleted)."""
    names = {c.id: c.name for c in db.scalars(select(models.Camera))}
    return _stacked_by(
        _events(db, date_from, date_to, camera_id, rule),
        lambda e: f"{e.camera_id}:{e.zone_id if e.zone_id is not None else e.zone_name}",
        lambda e: f"{e.zone_name} · {names.get(e.camera_id, f'Camera {e.camera_id}')}",
    )[:limit]


def _period_start(day: datetime.date, granularity: str) -> datetime.date:
    if granularity == "week":  # weeks start on Monday
        return day - datetime.timedelta(days=day.weekday())
    if granularity == "month":
        return day.replace(day=1)
    return day


def _next_period(start: datetime.date, granularity: str) -> datetime.date:
    if granularity == "week":
        return start + datetime.timedelta(days=7)
    if granularity == "month":
        return (start.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    return start + datetime.timedelta(days=1)


def _period_label(start: datetime.date, granularity: str) -> str:
    if granularity == "month":
        return start.strftime("%b %Y")
    label = f"{start.day} {start.strftime('%b')}"
    return f"w/c {label}" if granularity == "week" else label


def incidents_over_time(
    db: Session, date_from=None, date_to=None, camera_id=None, rule=None, granularity: str = "day"
) -> List[dict]:
    """One row per day/week/month in the range (zero-filled, oldest first),
    each split by rule type. Without dates: first incident .. today."""
    events = _events(db, date_from, date_to, camera_id, rule)
    groups = {g["key"]: g for g in _stacked_by(
        events, lambda e: _period_start(e.timestamp.date(), granularity).isoformat(), lambda e: ""
    )}
    end = date_to or datetime.date.today()
    start = date_from or min((e.timestamp.date() for e in events), default=end)
    rows, period = [], _period_start(start, granularity)
    while period <= end:
        g = groups.get(period.isoformat(), {"total": 0, "counts": {}})
        rows.append({
            "key": period.isoformat(), "name": _period_label(period, granularity),
            "total": g["total"], "counts": g["counts"],
        })
        period = _next_period(period, granularity)
    return rows


def incidents_by_hour(db: Session, date_from=None, date_to=None, camera_id=None, rule=None) -> List[dict]:
    """24 rows, hour 0-23 of the incident's (server-local) time, each split by rule type."""
    groups = {g["key"]: g for g in _stacked_by(
        _events(db, date_from, date_to, camera_id, rule), lambda e: e.timestamp.hour, lambda e: ""
    )}
    return [
        {"key": h, "name": f"{h:02d}", "total": groups.get(h, {}).get("total", 0),
         "counts": groups.get(h, {}).get("counts", {})}
        for h in range(24)
    ]


COACHING_STATUSES = [("to_review", "To Review"), ("coached", "Coached"), ("archived", "Archived")]


def coaching_status(db: Session, date_from=None, date_to=None, camera_id=None, rule=None) -> List[dict]:
    counts = Counter(e.status for e in _events(db, date_from, date_to, camera_id, rule))
    return [{"key": k, "label": label, "count": counts[k]} for k, label in COACHING_STATUSES if counts[k]]


def open_by_assignee(db: Session, camera_id=None, rule=None) -> List[dict]:
    """To Review incidents (any date -- it's the open backlog) per assignee,
    split by rule type; "Unassigned" last."""
    events = [e for e in _events(db, None, None, camera_id, rule) if e.status == "to_review"]
    rows = _stacked_by(events, lambda e: e.assigned_to or "", lambda e: e.assigned_to or "Unassigned")
    return sorted(rows, key=lambda r: r["key"] == "")  # stable: keeps biggest-first otherwise


# (key, label, min age in days inclusive, max exclusive -- None = no limit)
BACKLOG_BUCKETS = [
    ("lt1", "Under 1 day", 0, 1),
    ("1to3", "1–3 days", 1, 3),
    ("3to7", "3–7 days", 3, 7),
    ("gt7", "Over 7 days", 7, None),
]


def _backlog_bucket(age_days: float) -> str:
    for key, _label, lo, hi in BACKLOG_BUCKETS:
        if age_days >= lo and (hi is None or age_days < hi):
            return key
    return BACKLOG_BUCKETS[0][0]  # timestamp slightly in the future (clock skew)


def backlog_age(db: Session, camera_id=None, rule=None) -> List[dict]:
    """To Review incidents (any date) by how long since the incident, split by rule type."""
    now = datetime.datetime.now()
    events = [e for e in _events(db, None, None, camera_id, rule) if e.status == "to_review"]
    groups = {g["key"]: g for g in _stacked_by(
        events, lambda e: _backlog_bucket((now - e.timestamp).total_seconds() / 86400), lambda e: ""
    )}
    return [
        {"key": key, "name": label, "total": groups.get(key, {}).get("total", 0),
         "counts": groups.get(key, {}).get("counts", {})}
        for key, label, _lo, _hi in BACKLOG_BUCKETS
    ]


# (key, label, upper bound of km/h over the limit, exclusive -- None = no limit)
SPEED_OVER_BUCKETS = [
    ("0to2", "0–2 km/h", 2),
    ("2to5", "2–5 km/h", 5),
    ("5to10", "5–10 km/h", 10),
    ("gt10", "Over 10 km/h", None),
]


def _speed_bucket(over: float) -> str:
    for key, _label, hi in SPEED_OVER_BUCKETS:
        if hi is None or over < hi:
            return key
    return SPEED_OVER_BUCKETS[-1][0]


def speeding_report(db: Session, date_from=None, date_to=None, camera_id=None) -> dict:
    """Speeding incidents: how far over the limit (bucketed), and per camera
    the top speed (with the limit it broke), average km/h over and count."""
    names = {c.id: c.name for c in db.scalars(select(models.Camera))}
    buckets: Counter = Counter()
    cams: dict = {}
    for e in _events(db, date_from, date_to, camera_id, "speeding"):
        p = e.raw_payload or {}
        speed, limit = p.get("speed_kmh"), p.get("limit_kmh")
        if speed is None or limit is None:
            continue
        over = speed - limit
        buckets[_speed_bucket(over)] += 1
        c = cams.setdefault(e.camera_id, {
            "camera_id": e.camera_id, "name": names.get(e.camera_id, f"Camera {e.camera_id}"),
            "count": 0, "max_speed_kmh": speed, "limit_at_max_kmh": limit, "_over_sum": 0.0,
        })
        c["count"] += 1
        c["_over_sum"] += over
        if speed > c["max_speed_kmh"]:
            c["max_speed_kmh"], c["limit_at_max_kmh"] = speed, limit
    by_camera = [
        {**{k: v for k, v in c.items() if k != "_over_sum"},
         "max_speed_kmh": round(c["max_speed_kmh"], 1),
         "avg_over_kmh": round(c["_over_sum"] / c["count"], 1)}
        for c in cams.values()
    ]
    by_camera.sort(key=lambda c: -c["max_speed_kmh"])
    return {
        "over_limit": [{"key": k, "name": label, "count": buckets[k]} for k, label, _hi in SPEED_OVER_BUCKETS],
        "by_camera": by_camera,
    }


ACTIVITY_CLASSES = ("people", "vehicles", "forklifts")


def _activity_class(metric: str) -> str:
    if metric == "person":
        return "people"
    if metric in ("forklift", "tug"):
        return "forklifts"
    return "vehicles"


def activity_vs_incidents(db: Session, date_from=None, date_to=None, rule=None) -> List[dict]:
    """Per camera: how much traffic it sees vs its incidents. Activity comes
    from the Usage Heatmap counts -- one hit per tracked object per processed
    frame -- turned into approximate minutes in view at TARGET_FPS, so it
    measures time objects spend in view, not how many distinct ones."""
    H = models.HeatmapCell
    stmt = (
        select(H.camera_id, H.metric, func.sum(H.count))
        .where(~H.metric.like(f"{heatmap.VIOLATION_METRIC_PREFIX}%"))
        .group_by(H.camera_id, H.metric)
    )
    if date_from is not None:
        stmt = stmt.where(H.day >= date_from.isoformat())
    if date_to is not None:
        stmt = stmt.where(H.day <= date_to.isoformat())
    hits: dict = defaultdict(lambda: dict.fromkeys(ACTIVITY_CLASSES, 0))
    for camera_id, metric, total in db.execute(stmt):
        hits[camera_id][_activity_class(metric)] += int(total or 0)

    incidents = Counter(e.camera_id for e in _events(db, date_from, date_to, rule=rule) if e.camera_id is not None)
    names = {c.id: c.name for c in db.scalars(select(models.Camera))}
    per_minute = TARGET_FPS * 60
    rows = []
    for camera_id in set(hits) | set(incidents):
        minutes = {k: round(v / per_minute, 1) for k, v in hits.get(camera_id, dict.fromkeys(ACTIVITY_CLASSES, 0)).items()}
        total = round(sum(minutes.values()), 1)
        n = incidents.get(camera_id, 0)
        rows.append({
            "camera_id": camera_id,
            "name": names.get(camera_id, f"Camera {camera_id} (deleted)"),
            "activity_minutes": minutes,
            "total_minutes": total,
            "incidents": n,
            "per_100_minutes": round(n / total * 100, 2) if total else None,
        })
    rows.sort(key=lambda r: (-r["total_minutes"], -r["incidents"], r["name"]))
    return rows
