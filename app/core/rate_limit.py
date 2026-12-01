"""Limite les connexions, les inscriptions et les envois d'emails.

Les compteurs sont en base, partagés entre les processus (voir shared_limits.py)."""
import os
from dataclasses import dataclass

from fastapi import Request

from app.core import shared_limits
from app.core.login_devices import known_device_id
from app.core.shared_limits import LimitReached as TooManyAttempts
from app.core.shared_limits import Reservation

LOGIN_WINDOW = 15 * 60
MAX_PAIR_FAILURES = 5     # même adresse IP et même compte
MAX_DEVICE_FAILURES = 5   # appareil déjà utilisé pour ce compte
MAX_IP_FAILURES = 30      # même adresse IP, tous comptes confondus
MAX_EMAIL_FAILURES = 50   # même compte, depuis des appareils inconnus

REGISTRATION_WINDOW = 60 * 60
MAX_REGISTRATIONS = 20    # par adresse IP : une classe peut partager la même

MAX_EMAILS = 5            # par heure, par destinataire et par type d'email
MAX_DEVICE_LINKS = 20     # demandes par heure et par adresse IP
MAX_LINK_ATTEMPTS = 5     # mots de passe essayés avec un même lien d'inscription
MAX_PASSWORD_CHANGES = 5  # essais de changement de mot de passe par compte

_proxy_warning_shown = False


@dataclass(frozen=True)
class LoginAttempt:
    reservation: Reservation
    main_key: str  # compteur le plus précis, remis à zéro après une connexion réussie


def _warn_undeclared_proxy(request: Request) -> None:
    global _proxy_warning_shown
    if not _proxy_warning_shown and "x-forwarded-for" in request.headers:
        _proxy_warning_shown = True
        print(
            "[Sécurité] En-tête X-Forwarded-For reçu, mais TRUST_PROXY n'est pas activé. Derrière un proxy "
            "(Scalingo, Render…), ajoutez TRUST_PROXY=1 : sinon, tous les visiteurs partagent les mêmes limites."
        )


def client_ip(request: Request) -> str:
    """Adresse du client. X-Forwarded-For peut être falsifié : il n'est lu que derrière
    un proxy déclaré (TRUST_PROXY=1, par exemple sur Scalingo), en prenant la valeur
    ajoutée par le proxy (la dernière)."""
    direct = request.client.host if request.client else "inconnu"
    if os.getenv("TRUST_PROXY") != "1":
        _warn_undeclared_proxy(request)
        return direct
    chain = [x.strip() for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
    return chain[-1] if chain else direct


def start_login(request: Request, email: str) -> LoginAttempt:
    """À appeler avant de vérifier le mot de passe : la tentative compte comme un échec
    jusqu'à l'appel de login_succeeded."""
    device_id = known_device_id(request, email)
    if device_id:
        # Compteur séparé : les échecs des autres ne bloquent pas cet appareil.
        limits = [(f"device:{device_id}", MAX_DEVICE_FAILURES)]
    else:
        ip = client_ip(request)
        limits = [
            (f"pair:{ip}|{email}", MAX_PAIR_FAILURES),
            (f"ip:{ip}", MAX_IP_FAILURES),
            (f"email:{email}", MAX_EMAIL_FAILURES),
        ]
    return LoginAttempt(shared_limits.reserve(limits, LOGIN_WINDOW), limits[0][0])


def login_succeeded(attempt: LoginAttempt) -> None:
    """Retire la tentative réussie et remet à zéro le compteur le plus précis (appareil,
    ou adresse et compte). Les compteurs plus larges gardent les vrais échecs."""
    shared_limits.release(attempt.reservation, reset=attempt.main_key)


def start_registration(request: Request) -> None:
    shared_limits.reserve([(f"register:{client_ip(request)}", MAX_REGISTRATIONS)], REGISTRATION_WINDOW)


def start_email(kind: str, email: str) -> None:
    """Limite par type : des demandes d'inscription ne bloquent pas les liens d'appareil."""
    shared_limits.reserve([(f"email:{kind}|{email}", MAX_EMAILS)], 3600)


def start_device_link(request: Request) -> None:
    shared_limits.reserve([(f"device-link:{client_ip(request)}", MAX_DEVICE_LINKS)], 3600)


def start_verification(request: Request, token_hash: str) -> Reservation:
    return shared_limits.reserve([
        (f"verify:{token_hash}", MAX_LINK_ATTEMPTS),
        (f"verify-ip:{client_ip(request)}", MAX_IP_FAILURES),
    ], LOGIN_WINDOW)


def start_password_change(user_id: int) -> Reservation:
    return shared_limits.reserve([(f"password:{user_id}", MAX_PASSWORD_CHANGES)], LOGIN_WINDOW)


def password_change_succeeded(user_id: int, attempt: Reservation) -> None:
    shared_limits.release(attempt, reset=f"password:{user_id}")


def clear_all() -> None:
    shared_limits.clear_all()
