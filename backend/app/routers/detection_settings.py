from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import auth, camera_manager, crud, schemas
from ..database import get_db

RETENTION_FIELDS = {"archive_coached_after_days", "delete_archived_after_days"}

router = APIRouter(
    prefix="/api/detection-settings", tags=["detection-settings"],
    dependencies=[Depends(auth.require_admin)],
)


@router.get("", response_model=schemas.DetectionSettingsOut)
def get_detection_settings(db: Session = Depends(get_db)):
    return crud.get_detection_settings(db)


@router.put("", response_model=schemas.DetectionSettingsOut)
def update_detection_settings(
    data: schemas.DetectionSettingsUpdate, db: Session = Depends(get_db)
):
    settings = crud.get_detection_settings(db)
    merged_update = data.model_dump(exclude_unset=True)
    min_observations = merged_update.get(
        "confirmation_min_observations", settings.confirmation_min_observations
    )
    window_frames = merged_update.get(
        "confirmation_window_frames", settings.confirmation_window_frames
    )
    if min_observations > window_frames:
        raise HTTPException(
            400,
            "confirmation_min_observations must be <= confirmation_window_frames",
        )
    archive_days = merged_update.get("archive_coached_after_days", settings.archive_coached_after_days)
    delete_days = merged_update.get("delete_archived_after_days", settings.delete_archived_after_days)
    if delete_days and delete_days <= archive_days:
        raise HTTPException(
            400, "Delete archived after (days) must be 0 (never) or more than archive after (days)",
        )
    detection_changed = any(
        getattr(settings, k) != v for k, v in merged_update.items() if k not in RETENTION_FIELDS
    )
    settings = crud.update_detection_settings(db, settings, data)
    if not detection_changed:
        return settings  # retention only: no need to restart the cameras
    # These knobs are read once when a camera's VisionEngine is built (no
    # hot-reload, same as zones/calibration) -- restart every worker so the
    # change actually takes effect.
    camera_manager.restart_all(db)
    return settings
