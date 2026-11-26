import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from .. import analytics
from ..database import get_db

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


@router.get("/incidents-by-rule-type")
def incidents_by_rule_type(
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    camera_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    return analytics.incidents_by_rule_type(db, date_from, date_to, camera_id)


@router.get("/incidents-by-camera")
def incidents_by_camera(
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    rule_type: Optional[str] = None,
    db: Session = Depends(get_db),
):
    return analytics.incidents_by_camera(db, date_from, date_to, rule_type)


@router.get("/top-zones")
def top_zones(
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    camera_id: Optional[int] = None,
    rule_type: Optional[str] = None,
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
):
    return analytics.top_zones(db, date_from, date_to, camera_id, rule_type, limit)


@router.get("/incidents-over-time")
def incidents_over_time(
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    camera_id: Optional[int] = None,
    rule_type: Optional[str] = None,
    granularity: Literal["day", "week", "month"] = "day",
    db: Session = Depends(get_db),
):
    return analytics.incidents_over_time(db, date_from, date_to, camera_id, rule_type, granularity)


@router.get("/incidents-by-hour")
def incidents_by_hour(
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    camera_id: Optional[int] = None,
    rule_type: Optional[str] = None,
    db: Session = Depends(get_db),
):
    return analytics.incidents_by_hour(db, date_from, date_to, camera_id, rule_type)


@router.get("/coaching-status")
def coaching_status(
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    camera_id: Optional[int] = None,
    rule_type: Optional[str] = None,
    db: Session = Depends(get_db),
):
    return analytics.coaching_status(db, date_from, date_to, camera_id, rule_type)


@router.get("/open-by-assignee")
def open_by_assignee(
    camera_id: Optional[int] = None,
    rule_type: Optional[str] = None,
    db: Session = Depends(get_db),
):
    return analytics.open_by_assignee(db, camera_id, rule_type)


@router.get("/backlog-age")
def backlog_age(
    camera_id: Optional[int] = None,
    rule_type: Optional[str] = None,
    db: Session = Depends(get_db),
):
    return analytics.backlog_age(db, camera_id, rule_type)


@router.get("/speeding")
def speeding_report(
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    camera_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    return analytics.speeding_report(db, date_from, date_to, camera_id)


@router.get("/activity-vs-incidents")
def activity_vs_incidents(
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    rule_type: Optional[str] = None,
    db: Session = Depends(get_db),
):
    return analytics.activity_vs_incidents(db, date_from, date_to, rule_type)
