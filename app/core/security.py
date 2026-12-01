import secrets

from passlib.context import CryptContext

pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    return pwd_context.verify(password, hashed)


def new_session_key() -> str:
    """Clé aléatoire qui relie les jetons d'un compte à ce compte (voir app/core/session.py)."""
    return secrets.token_urlsafe(32)
