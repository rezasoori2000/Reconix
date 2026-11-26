from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .. import auth, crud, schemas
from ..database import get_db

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=schemas.LoginResponse)
def login(credentials: schemas.LoginRequest, request: Request, db: Session = Depends(get_db)):
    user = crud.get_user_by_username(db, credentials.username)
    if user is None or not auth.verify_password(
        credentials.password, user.password_hash, user.password_salt
    ):
        raise HTTPException(status_code=401, detail="Invalid username or password")
    token = auth.create_session(db, user)
    crud.record_login(db, user.username, request.client.host if request.client else None)
    role = crud.get_role(db, user.role_id)
    return schemas.LoginResponse(token=token, user=user, role=role)


@router.post("/logout", status_code=204)
def logout(request: Request, db: Session = Depends(get_db)):
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        auth.delete_session(db, auth_header.removeprefix("Bearer "))


@router.get("/me", response_model=schemas.MeResponse)
def me(user=Depends(auth.get_current_user), db: Session = Depends(get_db)):
    role = crud.get_role(db, user.role_id)
    return schemas.MeResponse(user=user, role=role)
