from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from .. import auth, camera_manager, crud, email_service, models, schemas
from ..database import get_db

router = APIRouter(prefix="/api/events", tags=["events"])


def delete_events_and_snapshots(db: Session, ids: list[int]) -> int:
    """Dismissing an event deletes it outright -- row, comments and snapshot
    JPEG -- so dismissed noise doesn't pile up in the DB or on disk."""
    deleted = crud.delete_events(db, ids)
    for event_id in deleted:
        camera_manager.event_snapshot_path(event_id).unlink(missing_ok=True)
        camera_manager.event_snapshot_path(event_id, zones=False).unlink(missing_ok=True)
    return len(deleted)


@router.get("", response_model=list[schemas.EventOut])
def list_events(
    status: Optional[schemas.EventStatus] = None,
    camera_id: Optional[int] = None,
    min_risk: Optional[int] = Query(None, ge=1, le=10),
    max_risk: Optional[int] = Query(None, ge=1, le=10),
    limit: int = 200,
    offset: int = 0,
    sort: Literal["date_desc", "date_asc", "risk_desc", "risk_asc", "zone", "rule"] = "date_desc",
    assigned_to: Optional[str] = None,
    db: Session = Depends(get_db),
):
    return crud.get_events(
        db, status=status, camera_id=camera_id, min_risk=min_risk, max_risk=max_risk,
        limit=limit, offset=offset, sort=sort, assigned_to=assigned_to,
    )


@router.get("/camera-ids", response_model=list[int])
def event_camera_ids(db: Session = Depends(get_db)):
    """Cameras with at least one event, for the Coaching Workbench camera filter."""
    return crud.get_event_camera_ids(db)


@router.get("/assignable-users", response_model=list[str])
def assignable_users(db: Session = Depends(get_db)):
    return crud.get_assignable_usernames(db)


@router.get("/assigned-to-me/count")
def assigned_to_me_count(
    db: Session = Depends(get_db), user: models.User = Depends(auth.get_current_user)
):
    """To-review events assigned to the logged-in user (header button)."""
    return {"count": crud.count_assigned_to_review(db, user.username)}


@router.post("/{event_id}/assign", response_model=schemas.EventOut)
def assign_event(
    event_id: int,
    body: schemas.EventAssign,
    db: Session = Depends(get_db),
    user: models.User = Depends(auth.get_current_user),
):
    event = crud.get_event(db, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    if body.username is not None and body.username not in crud.get_assignable_usernames(db):
        raise HTTPException(status_code=400, detail="That user can't open the Coaching Workbench")
    if body.username != event.assigned_to:
        event.assigned_to = body.username
        db.commit()
        db.refresh(event)
        crud.create_comment(
            db, event_id, f"Assigned to {body.username}" if body.username else "Unassigned", user.username
        )
    return event


@router.post("/bulk-status")
def bulk_update_events(update: schemas.EventBulkUpdate, db: Session = Depends(get_db)):
    if update.status == "dismissed":
        return {"updated": delete_events_and_snapshots(db, update.ids)}
    updated = crud.bulk_update_event_status(db, update.ids, update.status)
    return {"updated": updated}


@router.get("/{event_id}", response_model=schemas.EventOut)
def get_event(event_id: int, db: Session = Depends(get_db)):
    event = crud.get_event(db, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return event


@router.patch("/{event_id}", response_model=schemas.EventOut)
def update_event(event_id: int, update: schemas.EventUpdate, db: Session = Depends(get_db)):
    event = crud.get_event(db, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    if update.status == "dismissed":
        out = schemas.EventOut.model_validate(event)
        delete_events_and_snapshots(db, [event_id])
        return out
    return crud.update_event(db, event, update.status, update.risk_score)


@router.get("/{event_id}/snapshot")
def get_event_snapshot(event_id: int, zones: bool = True, db: Session = Depends(get_db)):
    event = crud.get_event(db, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    path = camera_manager.event_snapshot_path(event_id, zones)
    if not path.exists():
        path = camera_manager.event_snapshot_path(event_id)  # older event: no zone-less copy
    if not event.has_snapshot or not path.exists():
        raise HTTPException(status_code=404, detail="No snapshot recorded for this event")
    return FileResponse(path, media_type="image/jpeg")


@router.post("/{event_id}/email", status_code=204)
def email_event_snapshot(
    event_id: int,
    body: schemas.EventEmailRequest,
    db: Session = Depends(get_db),
    user: models.User = Depends(auth.get_current_user),
):
    event = crud.get_event(db, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    path = camera_manager.event_snapshot_path(event_id)
    if not event.has_snapshot or not path.exists():
        raise HTTPException(status_code=404, detail="No snapshot recorded for this event")
    try:
        email_service.send_incident_email(
            to_address=body.to_address,
            subject=body.subject,
            body=body.body,
            attachment_bytes=path.read_bytes(),
            attachment_name=f"incident-{event_id}.jpg",
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to send email: {exc}") from exc
    # Audit trail: who emailed the snapshot, to whom and when, in the comment log.
    crud.create_comment(db, event_id, f"Emailed snapshot to {body.to_address}", user.username)


@router.get("/{event_id}/comments", response_model=list[schemas.EventCommentOut])
def list_comments(event_id: int, db: Session = Depends(get_db)):
    event = crud.get_event(db, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return crud.get_comments(db, event_id)


@router.post("/{event_id}/comments", response_model=schemas.EventCommentOut, status_code=201)
def add_comment(
    event_id: int,
    comment_in: schemas.EventCommentCreate,
    db: Session = Depends(get_db),
    user: models.User = Depends(auth.get_current_user),
):
    event = crud.get_event(db, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return crud.create_comment(db, event_id, comment_in.text, user.username)
