import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from .. import auth, crud, schemas
from ..database import get_db

router = APIRouter(
    prefix="/api/reports",
    tags=["reports"],
    dependencies=[Depends(auth.require_page("/reports/logins"))],
)


@router.get("/logins", response_model=list[schemas.LoginRecordOut])
def login_report(
    username: Optional[str] = None,
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    limit: int = Query(1000, ge=1, le=5000),
    db: Session = Depends(get_db),
):
    """Successful logins, newest first. Dates are inclusive."""
    return crud.get_login_records(db, username, date_from, date_to, limit)


@router.get("/logins/usernames", response_model=list[str])
def login_report_usernames(db: Session = Depends(get_db)):
    """Everyone who appears in the login log, for the user filter."""
    return crud.get_login_usernames(db)


@router.get("/logins/summary")
def login_report_summary(
    username: Optional[str] = None,
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    db: Session = Depends(get_db),
):
    """Charts for the Login Report: logins per day and per user. Dates are inclusive."""
    return crud.get_login_summary(db, username, date_from, date_to)
