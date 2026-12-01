import hashlib
import os
import secrets
import time
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, HTTPException, Depends, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import PendingRegistrationDB, UserDB
from app.models.auth import (
    EmailRequest, EmailVerification, LinkToken, Message, Token, UserCreate, UserLogin, password_level,
)
from app.core.security import hash_password, verify_password
from app.core.session import create_user_token, open_session
from app.core.dependencies import get_current_user
from app.core import mailer, rate_limit
from app.core.login_devices import accept_device_link, create_device_link_token, remember_device


router = APIRouter(prefix="/auth", tags=["Auth"])

INVALID_CREDENTIALS = "Identifiants invalides"
INVALID_LINK = "Lien ou mot de passe invalide, ou lien expiré"
REGISTRATION_LINK_SECONDS = 24 * 3600
# Mêmes réponses que le compte existe ou non.
REGISTRATION_MESSAGE = "Consultez vos emails pour terminer l'inscription. Pensez à vérifier les spams."
DEVICE_LINK_MESSAGE = "Si un compte existe avec cette adresse, un lien valable une heure vient d'être envoyé."
# Hash de référence : vérifié quand l'adresse n'existe pas, pour que la réponse prenne
# le même temps et ne révèle pas quelles adresses ont un compte.
_DUMMY_HASH = hash_password("smart-fridge-dummy-password")


def too_many_attempts(error: rate_limit.TooManyAttempts, what: str) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail=f"Trop {what}. Réessayez dans {max(1, error.retry_after // 60)} min.",
        headers={"Retry-After": str(error.retry_after)},
    )


def is_https(request: Request) -> bool:
    """HTTPS direct, ou derrière un proxy qui termine le TLS (Scalingo, Render…)."""
    if os.getenv("COOKIE_SECURE") in {"0", "1"}:
        return os.getenv("COOKIE_SECURE") == "1"
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    return request.url.scheme == "https" or forwarded == "https"


def set_auth_cookie(request: Request, response: Response, token: str, remember_me: bool = False):
    cookie_options = {
        "key": "access_token",
        "value": token,
        "httponly": True,
        "samesite": "lax",
        # Secure : le cookie n'est envoyé qu'en HTTPS une fois le site en ligne.
        "secure": is_https(request),
    }

    # Sans « Rester connecté », le cookie est un cookie de session :
    # il disparaît lorsque le navigateur est complètement fermé.
    if remember_me:
        cookie_options["max_age"] = 60 * 60 * 24 * 30

    response.set_cookie(**cookie_options)


def _register_by_email(db: Session, background: BackgroundTasks, email: str, hashed_password: str) -> None:
    """Le compte n'est créé qu'après confirmation. Le travail est le même que l'adresse
    soit connue ou non, pour que le temps de réponse ne révèle rien."""
    try:
        rate_limit.start_email("registration", email)
    except rate_limit.TooManyAttempts:
        return  # réponse neutre : les liens déjà envoyés restent valables

    exists = db.query(UserDB.id).filter(UserDB.email == email).first() is not None
    token, now = secrets.token_urlsafe(32), time.time()
    db.query(PendingRegistrationDB).filter(PendingRegistrationDB.expires_at <= now).delete()
    db.add(PendingRegistrationDB(
        token_hash=hashlib.sha256(token.encode()).hexdigest(),
        email=email,
        hashed_password=hashed_password,
        expires_at=now + REGISTRATION_LINK_SECONDS,
    ))
    db.commit()

    if exists:
        subject = "Smart Fridge : vous avez déjà un compte"
        body = (
            "Une inscription a été demandée avec votre adresse, mais vous avez déjà un compte.\n"
            "Connectez-vous avec votre mot de passe habituel. Si cette demande ne vient pas de vous, "
            "vous n'avez rien à faire."
        )
    else:
        subject = "Smart Fridge : confirmez votre inscription"
        body = (
            "Pour créer votre compte, ouvrez ce lien dans les 24 heures, puis saisissez le mot de passe "
            f"choisi à l'inscription :\n\n{mailer.build_link('/verify-email', token)}\n\n"
            "Si cette demande ne vient pas de vous, ignorez cet email : aucun compte ne sera créé."
        )
    background.add_task(mailer.send_in_background, email, subject, body)


@router.post("/register", response_model=Token | Message)
def register(
    user: UserCreate,
    request: Request,
    response: Response,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
):
    try:
        rate_limit.start_registration(request)
    except rate_limit.TooManyAttempts as error:
        raise too_many_attempts(error, "d'inscriptions depuis cette adresse")

    hashed = hash_password(user.password)
    if mailer.is_enabled():
        _register_by_email(db, background, user.email, hashed)
        response.status_code = 202
        return Message(message=REGISTRATION_MESSAGE)

    # Sans envoi d'emails, il faut dire que l'adresse est déjà utilisée.
    if db.query(UserDB.id).filter(UserDB.email == user.email).first():
        raise HTTPException(status_code=400, detail="Email déjà utilisé")
    new_user = UserDB(email=user.email, hashed_password=hashed, password_level=password_level(user.password))
    db.add(new_user)
    try:
        db.commit()
    except IntegrityError:
        # Deux inscriptions simultanées avec le même email.
        db.rollback()
        raise HTTPException(status_code=400, detail="Email déjà utilisé")
    db.refresh(new_user)
    return Token(access_token=create_user_token(db, new_user))


@router.post("/verify-email", response_model=Message)
def verify_email(data: EmailVerification, request: Request, db: Session = Depends(get_db)):
    """Crée le compte. Il faut le lien ET le mot de passe choisi à l'inscription : si
    quelqu'un a utilisé l'adresse d'une autre personne, ouvrir le lien ne suffit pas."""
    token_hash = hashlib.sha256(data.token.encode()).hexdigest()
    try:
        attempt = rate_limit.start_verification(request, token_hash)
    except rate_limit.TooManyAttempts as error:
        raise too_many_attempts(error, "de tentatives")

    pending = db.query(PendingRegistrationDB).filter(
        PendingRegistrationDB.token_hash == token_hash, PendingRegistrationDB.expires_at > time.time()
    ).first()
    password_ok = verify_password(data.password, pending.hashed_password if pending else _DUMMY_HASH)
    if not pending or not password_ok:
        raise HTTPException(status_code=400, detail=INVALID_LINK)

    email = pending.email
    db.add(UserDB(
        email=email, hashed_password=pending.hashed_password, password_level=password_level(data.password),
    ))
    db.query(PendingRegistrationDB).filter(PendingRegistrationDB.email == email).delete(
        synchronize_session=False
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # un compte utilise déjà cette adresse
        raise HTTPException(status_code=400, detail=INVALID_LINK)
    rate_limit.shared_limits.release(attempt)
    return Message(message="Votre compte est créé. Vous pouvez vous connecter.")


@router.post("/device-link", response_model=Message, status_code=202)
def request_device_link(
    data: EmailRequest, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)
):
    """Envoie un lien qui débloque un nouvel appareil. Il ne remplace pas le mot de passe."""
    if not mailer.is_enabled():
        raise HTTPException(status_code=404, detail="Envoi d'emails désactivé")
    try:
        rate_limit.start_device_link(request)
    except rate_limit.TooManyAttempts as error:
        raise too_many_attempts(error, "de demandes")

    try:
        rate_limit.start_email("device", data.email)
    except rate_limit.TooManyAttempts:
        return Message(message=DEVICE_LINK_MESSAGE)  # les liens déjà envoyés restent valables

    link = mailer.build_link("/trust-device", create_device_link_token(data.email))
    if db.query(UserDB.id).filter(UserDB.email == data.email).first():
        background.add_task(
            mailer.send_in_background,
            data.email,
            "Smart Fridge : utiliser un nouvel appareil",
            "Ouvrez ce lien dans l'heure, sur l'appareil que vous voulez utiliser, puis connectez-vous avec "
            f"votre mot de passe :\n\n{link}\n\n"
            "Si cette demande ne vient pas de vous, n'ouvrez pas ce lien et ne le transmettez à personne.",
        )
    return Message(message=DEVICE_LINK_MESSAGE)


@router.post("/trust-device", response_model=Message)
def trust_device(data: LinkToken, request: Request, response: Response):
    if not accept_device_link(response, data.token, secure=is_https(request)):
        raise HTTPException(status_code=400, detail="Lien invalide ou expiré")
    return Message(message="Cet appareil est reconnu. Vous pouvez vous connecter avec votre mot de passe.")


@router.post("/login", response_model=Token)
def login(user: UserLogin, request: Request, response: Response, db: Session = Depends(get_db)):
    try:
        attempt = rate_limit.start_login(request, user.email)
    except rate_limit.TooManyAttempts as error:
        raise too_many_attempts(error, "de tentatives de connexion")

    db_user = db.query(UserDB).filter(UserDB.email == user.email).first()
    # Toujours une vérification de hash, que le compte existe ou non.
    password_ok = verify_password(user.password, db_user.hashed_password if db_user else _DUMMY_HASH)
    if not db_user or not password_ok:
        raise HTTPException(status_code=400, detail=INVALID_CREDENTIALS)

    token_lifetime = timedelta(days=30) if user.remember_me else timedelta(hours=12)
    token = open_session(db, db_user, user.password, token_lifetime)
    if token is None:
        # Mot de passe changé ou compte supprimé pendant la connexion.
        raise HTTPException(status_code=400, detail=INVALID_CREDENTIALS)
    rate_limit.login_succeeded(attempt)
    set_auth_cookie(request, response, token, remember_me=user.remember_me)
    remember_device(response, user.email, secure=is_https(request))
    return Token(access_token=token)


@router.get("/me")
def me(user = Depends(get_current_user)):
    return {"id": user.id, "email": user.email}
