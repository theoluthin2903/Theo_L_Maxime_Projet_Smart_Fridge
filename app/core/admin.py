from fastapi import HTTPException, Request

from app.core.session import get_token_from_request, get_user_from_token, has_weak_password
from app.db.database import SessionLocal
from app.db.models import UserDB


def get_current_admin(request: Request) -> UserDB:
    with SessionLocal() as db:
        user = get_user_from_token(db, get_token_from_request(request))
        if not user or not user.is_admin or has_weak_password(user):
            raise HTTPException(status_code=403, detail="Accès administrateur requis")
        # Detach the ORM object before the session closes.
        db.expunge(user)
        return user
