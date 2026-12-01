"""Envoi d'emails par SMTP, avec n'importe quel fournisseur.

Sans réglage SMTP, l'envoi est désactivé : l'inscription reste directe et les liens
pour les nouveaux appareils ne sont pas proposés."""
import os
import smtplib
import ssl
from email.message import EmailMessage
from urllib.parse import urlsplit

REQUIRED = ("SMTP_HOST", "SMTP_FROM", "APP_BASE_URL")
TIMEOUT_SECONDS = 10


def _setting(name: str) -> str:
    return os.getenv(name, "").strip()


def is_enabled() -> bool:
    return all(_setting(name) for name in REQUIRED)


def check_configuration() -> None:
    """Refuse de démarrer avec des réglages incomplets. Sinon, la confirmation par email
    semblerait active alors qu'elle ne l'est pas."""
    missing = [name for name in REQUIRED if not _setting(name)]
    if len(missing) == len(REQUIRED):
        return
    if missing:
        raise RuntimeError("Réglages d'envoi d'emails incomplets. Il manque : " + ", ".join(missing))

    url = urlsplit(_setting("APP_BASE_URL"))
    is_local = url.hostname in {"localhost", "127.0.0.1"}
    if not url.hostname or url.scheme not in ({"http", "https"} if is_local else {"https"}):
        raise RuntimeError("APP_BASE_URL doit commencer par https:// (http:// est accepté en local)")
    if _setting("SMTP_SECURITY") not in {"", "starttls", "ssl"}:
        raise RuntimeError("SMTP_SECURITY doit valoir starttls ou ssl")
    if not (_setting("SMTP_PORT") or "587").isdigit():
        raise RuntimeError("SMTP_PORT doit être un nombre")


def build_link(path: str, token: str) -> str:
    """Le domaine vient des réglages, jamais de l'en-tête Host. Le jeton est après « # » :
    le navigateur ne l'envoie pas au serveur, donc il n'apparaît pas dans ses journaux."""
    return f"{_setting('APP_BASE_URL').rstrip('/')}{path}#token={token}"


def send(to: str, subject: str, body: str) -> None:
    message = EmailMessage()
    message["From"] = _setting("SMTP_FROM")
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)

    host = _setting("SMTP_HOST")
    use_ssl = _setting("SMTP_SECURITY") == "ssl"
    port = int(_setting("SMTP_PORT") or (465 if use_ssl else 587))
    context = ssl.create_default_context()
    if use_ssl:
        server = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT_SECONDS, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS)
    with server:
        if not use_ssl:
            server.starttls(context=context)  # échoue si le chiffrement est impossible
        if _setting("SMTP_USER"):
            server.login(_setting("SMTP_USER"), os.getenv("SMTP_PASSWORD", ""))
        server.send_message(message)


def send_in_background(to: str, subject: str, body: str) -> None:
    """Après la réponse HTTP : un échec ne doit pas révéler si un compte existe."""
    try:
        send(to, subject, body)
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        # Ni l'adresse ni le lien dans les journaux.
        print(f"[Email] Envoi impossible : {type(exc).__name__}")
