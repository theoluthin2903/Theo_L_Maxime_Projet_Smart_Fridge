import os
from datetime import datetime, timedelta, timezone

import jwt  # PyJWT
from dotenv import load_dotenv

load_dotenv()

SECRET_KEY = os.getenv("JWT_SECRET_KEY")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60

# Sans clé (ou avec une clé trop courte), les jetons seraient faciles à falsifier :
# on refuse de démarrer plutôt que de planter à la première connexion.
if not SECRET_KEY or len(SECRET_KEY) < 32:
    raise RuntimeError(
        "JWT_SECRET_KEY manquante ou trop courte (32 caractères minimum). "
        "Générez-en une avec : python -c \"import secrets; print(secrets.token_urlsafe(48))\" "
        "puis ajoutez-la dans le fichier .env."
    )


def encode_token(claims: dict) -> str:
    return jwt.encode(claims, SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str) -> dict | None:
    """Contenu d'un jeton valide, sinon None. Seul endroit qui vérifie une signature.

    Seul HS256 est accepté, et une date d'expiration est obligatoire."""
    try:
        return jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
            # iat (date de création) ne sert pas à la sécurité ici. Le vérifier refuserait
            # un jeton créé par un serveur dont l'heure est légèrement en avance.
            options={"require": ["exp"], "verify_iat": False},
        )
    except (jwt.PyJWTError, ValueError):
        return None


def create_access_token(data: dict, expires_delta: timedelta | None = None):
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire, "iat": now})
    return encode_token(to_encode)
