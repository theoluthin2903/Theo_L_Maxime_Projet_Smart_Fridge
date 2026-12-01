"""Reconnaît un navigateur qui s'est déjà connecté à un compte.

Ce cookie ne connecte personne : il faut toujours le mot de passe. Il donne au
navigateur son propre compteur d'échecs. Des échecs provoqués par quelqu'un d'autre
ne bloquent donc pas le titulaire sur un appareil qu'il a déjà utilisé."""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Request, Response

from app.core.jwt import SECRET_KEY, decode_token, encode_token

COOKIE_NAME = "known_device"
COOKIE_PATH = "/auth/login"
LIFETIME = timedelta(days=180)
_TOKEN_TYPE = "known-device"

# Lien envoyé par email pour débloquer un nouvel appareil. Il dure autant que la
# limite d'envoi : épuiser cette limite laisse donc toujours un lien valable.
LINK_LIFETIME = timedelta(hours=1)
_LINK_TYPE = "device-link"


def _account_mark(email: str) -> str:
    """Empreinte du compte : l'email n'apparaît pas en clair dans le cookie."""
    return hmac.new(SECRET_KEY.encode(), f"device:{email}".encode(), hashlib.sha256).hexdigest()


def _encode(token_type: str, mark: str, token_id: str, lifetime: timedelta) -> str:
    # Pas de « sub » ni de « sid » : ces jetons ne peuvent pas ouvrir de session.
    return encode_token(
        {"typ": token_type, "dev": mark, "jti": token_id, "exp": datetime.now(timezone.utc) + lifetime}
    )


def _decode(token: str, token_type: str) -> tuple[str, str] | None:
    """(empreinte du compte, identifiant) d'un jeton valide de ce type, sinon None."""
    payload = decode_token(token)
    if payload is None:
        return None
    mark, token_id = payload.get("dev"), payload.get("jti")
    if payload.get("typ") != token_type or not isinstance(mark, str) or not isinstance(token_id, str):
        return None
    return mark, token_id


def _set_cookie(response: Response, mark: str, device_id: str, secure: bool) -> None:
    response.set_cookie(
        key=COOKIE_NAME,
        value=_encode(_TOKEN_TYPE, mark, device_id, LIFETIME),
        max_age=int(LIFETIME.total_seconds()),
        path=COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=secure,
    )


def known_device_id(request: Request, email: str) -> str | None:
    """Identifiant du navigateur s'il s'est déjà connecté à ce compte, sinon None."""
    decoded = _decode(request.cookies.get(COOKIE_NAME) or "", _TOKEN_TYPE)
    if not decoded or not hmac.compare_digest(decoded[0], _account_mark(email)):
        return None
    return decoded[1]


def remember_device(response: Response, email: str, secure: bool) -> None:
    _set_cookie(response, _account_mark(email), secrets.token_urlsafe(16), secure)


def create_device_link_token(email: str) -> str:
    return _encode(_LINK_TYPE, _account_mark(email), secrets.token_urlsafe(16), LINK_LIFETIME)


def accept_device_link(response: Response, token: str, secure: bool) -> bool:
    """Reconnaît cet appareil. Il garde l'identifiant du lien : rouvrir un même lien ne
    donne donc pas de nouveaux essais de mot de passe."""
    decoded = _decode(token, _LINK_TYPE)
    if not decoded:
        return False
    _set_cookie(response, *decoded, secure)
    return True
