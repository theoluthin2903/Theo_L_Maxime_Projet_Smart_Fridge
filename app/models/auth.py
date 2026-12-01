import re

from pydantic import BaseModel, Field, field_validator

EMAIL_RE = re.compile(r"^[^\s@<>\"']+@[^\s@<>\"']+\.[^\s@<>\"']+$")


def normalize_email(value: str) -> str:
    email = value.strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise ValueError("Adresse e-mail invalide")
    return email


MIN_PASSWORD_LENGTH = 8
MIN_ADMIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128  # évite un hachage interminable


def check_password(value: str, *, admin: bool = False) -> str:
    """Règles communes à l'inscription, à l'administration et à create_admin.py."""
    minimum = MIN_ADMIN_PASSWORD_LENGTH if admin else MIN_PASSWORD_LENGTH
    if not minimum <= len(value) <= MAX_PASSWORD_LENGTH:
        raise ValueError(f"Le mot de passe doit contenir de {minimum} à {MAX_PASSWORD_LENGTH} caractères")
    if not re.search(r"[A-Za-z]", value) or not re.search(r"\d", value):
        raise ValueError("Le mot de passe doit contenir au moins une lettre et un chiffre")
    return value


def password_level(value: str) -> int:
    """0 : règles non respectées, 1 : règles utilisateur, 2 : règles administrateur."""
    for level, admin in ((2, True), (1, False)):
        try:
            check_password(value, admin=admin)
            return level
        except ValueError:
            continue
    return 0


class UserCreate(BaseModel):
    email: str
    password: str

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        return check_password(value)


class UserLogin(BaseModel):
    email: str
    # Pas de règle de robustesse ici : les comptes créés avant la règle des 8 caractères doivent pouvoir se connecter.
    password: str = Field(..., min_length=1, max_length=128)
    remember_me: bool = False

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str) -> str:
        return value.strip().lower()


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class Message(BaseModel):
    message: str


class EmailRequest(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str) -> str:
        return normalize_email(value)


class LinkToken(BaseModel):
    token: str = Field(..., min_length=1, max_length=1000)


class EmailVerification(LinkToken):
    password: str = Field(..., min_length=1, max_length=MAX_PASSWORD_LENGTH)
