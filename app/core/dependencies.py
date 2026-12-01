from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from app.core.session import get_user_from_token, has_weak_password
from app.db.database import get_db

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

def get_current_user(token: str = Depends(oauth2_scheme), db=Depends(get_db)):
    user = get_user_from_token(db, token)
    if not user:
        raise HTTPException(status_code=401, detail="Session invalide ou expirée")
    if has_weak_password(user):
        raise HTTPException(status_code=403, detail="Mot de passe à changer sur la page /password")

    return user
