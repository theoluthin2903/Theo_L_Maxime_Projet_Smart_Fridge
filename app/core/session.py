"""Vérification et révocation des sessions : seul endroit où un jeton de session est vérifié.

Chaque compte possède une clé de session aléatoire (users.session_key), copiée dans
ses jetons (« sid »). Un jeton n'est accepté que si le compte existe et que les deux
clés sont identiques. Changer la clé révoque donc tous les jetons du compte, et un
ancien jeton ne donne pas accès à un nouveau compte qui aurait repris le même id."""
from datetime import timedelta

from fastapi import Request
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session

from app.core.jwt import create_access_token, decode_token
from app.core.security import hash_password, new_session_key
from app.db.database import SessionLocal
from app.db.models import UserDB
from app.models.auth import password_level


def get_token_from_request(request: Request) -> str | None:
    token = request.cookies.get("access_token")
    if token:
        return token

    auth_header = request.headers.get("authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        return auth_header.split(" ", 1)[1]

    return None


def create_user_token(db: Session, user: UserDB, expires_delta: timedelta | None = None) -> str:
    if not user.session_key:
        # Compte créé avant l'ajout des clés de session. La condition IS NULL évite
        # que deux connexions simultanées remplacent la clé l'une de l'autre.
        db.query(UserDB).filter(UserDB.id == user.id, UserDB.session_key.is_(None)).update(
            {UserDB.session_key: new_session_key()}, synchronize_session=False
        )
        db.commit()
        db.refresh(user)
    return create_access_token({"sub": str(user.id), "sid": user.session_key}, expires_delta)


def open_session(db: Session, user: UserDB, password: str, expires_delta: timedelta) -> str | None:
    """Jeton pour un mot de passe qui vient d'être vérifié.

    Enregistre aussi si ce mot de passe respecte les règles. Renvoie None si le compte
    a changé de mot de passe ou a été supprimé entre-temps : un ancien mot de passe ne
    doit pas ouvrir une session révoquée."""
    user_id, verified_hash = user.id, user.hashed_password
    level = password_level(password)
    for _ in range(3):
        key = user.session_key
        if key and user.password_level == level:
            break
        new_key = key or new_session_key()
        same_key = UserDB.session_key == key if key else UserDB.session_key.is_(None)
        changed = db.query(UserDB).filter(
            UserDB.id == user_id, UserDB.hashed_password == verified_hash, same_key
        ).update({UserDB.session_key: new_key, UserDB.password_level: level}, synchronize_session=False)
        db.commit()
        if changed:
            key = new_key
            break
        # Une autre requête a modifié le compte : on relit avant de réessayer.
        try:
            db.refresh(user)
        except InvalidRequestError:
            return None
        if user.hashed_password != verified_hash:
            return None
    else:
        return None
    return create_access_token({"sub": str(user_id), "sid": key}, expires_delta)


def get_user_from_token(db: Session, token: str | None) -> UserDB | None:
    """Compte correspondant à un jeton valide et non révoqué, sinon None."""
    if not token:
        return None
    payload = decode_token(token)
    if payload is None:
        return None
    try:
        user_id = int(payload["sub"])
    except (KeyError, ValueError, TypeError):
        return None

    session_key = payload.get("sid")
    if not isinstance(session_key, str) or not session_key:
        return None
    return db.query(UserDB).filter(UserDB.id == user_id, UserDB.session_key == session_key).first()


def has_weak_password(user: UserDB) -> bool:
    """Vrai si le mot de passe ne respecte pas les règles de ce type de compte."""
    return (user.password_level or 0) < (2 if user.is_admin else 1)


def _load_session(request: Request) -> tuple[int | None, bool]:
    """(id du compte ou None, mot de passe à changer). La base n'est lue qu'une fois
    par requête HTTP."""
    cached = getattr(request.state, "session_info", None)
    if cached is None:
        cached = (None, False)
        token = get_token_from_request(request)
        if token:
            with SessionLocal() as db:
                user = get_user_from_token(db, token)
                if user:
                    cached = (user.id, has_weak_password(user))
        request.state.session_info = cached
    return cached


def current_user_id(request: Request) -> int | None:
    """Id du compte connecté, sinon None."""
    return _load_session(request)[0]


def must_change_password(request: Request) -> bool:
    return _load_session(request)[1]


def set_password(user: UserDB, password: str) -> None:
    """Change le mot de passe et révoque les jetons. L'appelant vérifie d'abord les
    règles (check_password) et valide ensuite la transaction."""
    user.hashed_password = hash_password(password)
    user.password_level = password_level(password)
    revoke_sessions(user)


def revoke_sessions(user: UserDB) -> None:
    """Révoque tous les jetons du compte. L'appelant doit ensuite valider la transaction."""
    user.session_key = new_session_key()
