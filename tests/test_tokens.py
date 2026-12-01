"""Tests des jetons et des dépendances : `python -m pytest`"""
import base64
import hashlib
import hmac
import json
import re
import time
from datetime import timedelta
from pathlib import Path

import pytest

from app.core import jwt as tokens

ROOT = Path(__file__).resolve().parent.parent

# Jeton fictif créé avec python-jose 3.5.0, avant son remplacement par PyJWT.
JOSE_KEY = "cle-fictive-de-compatibilite-0123456789"
JOSE_TOKEN = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJzdWIiOiI3Iiwic2lkIjoiYWJjIiwiaWF0IjoxNzAwMDAwMDAwLCJleHAiOjQxMDI0NDQ4MDB9."
    "iG96yHCEg0C8CN4_d4V9lF9e6tRp2dnDm2DKu57O3x0"
)


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def forge(claims, alg="HS256", key=None, digest=hashlib.sha256):
    """Fabrique un jeton sans bibliothèque JWT, pour choisir librement son contenu."""
    body = claims if isinstance(claims, bytes) else json.dumps(claims).encode()
    signed = b64(json.dumps({"alg": alg, "typ": "JWT"}).encode()) + "." + b64(body)
    signature = hmac.new((key or tokens.SECRET_KEY).encode(), signed.encode(), digest).digest()
    return signed + "." + ("" if alg == "none" else b64(signature))


def claims(**changes):
    now = int(time.time())
    return {"sub": "7", "sid": "abc", "iat": now, "exp": now + 600, **changes}


def test_un_jeton_cree_avec_python_jose_reste_lisible(monkeypatch):
    monkeypatch.setattr(tokens, "SECRET_KEY", JOSE_KEY)
    assert tokens.decode_token(JOSE_TOKEN) == {"sub": "7", "sid": "abc", "iat": 1700000000, "exp": 4102444800}


def test_le_format_des_jetons_ne_change_pas():
    token = tokens.create_access_token({"sub": "7", "sid": "abc"}, timedelta(hours=1))
    header, body, _ = token.split(".")
    assert json.loads(base64.urlsafe_b64decode(header + "==")) == {"alg": "HS256", "typ": "JWT"}
    payload = json.loads(base64.urlsafe_b64decode(body + "=="))
    assert payload == tokens.decode_token(token)
    assert set(payload) == {"sub", "sid", "iat", "exp"} and payload["exp"] - payload["iat"] == 3600


def test_un_jeton_valide_est_accepte():
    assert tokens.decode_token(forge(claims()))["sub"] == "7"
    # Une petite différence d'heure entre deux serveurs ne bloque pas la connexion.
    assert tokens.decode_token(forge(claims(iat=int(time.time()) + 5)))["sub"] == "7"


@pytest.mark.parametrize("alg, digest", [
    ("none", hashlib.sha256), ("None", hashlib.sha256), ("HS384", hashlib.sha384),
    ("HS512", hashlib.sha512), ("RS256", hashlib.sha256), ("ES256", hashlib.sha256),
])
def test_seul_hs256_est_accepte(alg, digest):
    assert tokens.decode_token(forge(claims(), alg=alg, digest=digest)) is None


def test_un_jeton_mal_signe_expire_ou_sans_expiration_est_refuse():
    without_exp = claims()
    del without_exp["exp"]
    for bad in (
        forge(claims(), key="une-autre-cle-fictive-0123456789-abcdef"),
        forge(claims(exp=int(time.time()) - 10)),
        forge(without_exp),
        forge(claims(exp="bientot")),
        forge(b"[1, 2]"),
        forge(b"pas du json"),
        forge(claims())[:-4] + "AAAA",
        "", "a.b", "a.b.c", "é.è.à", "." * 50,
    ):
        assert tokens.decode_token(bad) is None, bad


def requirements():
    return {path.name: path.read_text(encoding="utf-8-sig") for path in ROOT.glob("requirements*.txt")}


def test_les_paquets_retires_ne_sont_plus_utilises():
    for name, content in requirements().items():
        assert not re.search(r"python-jose|deep-translator|ecdsa", content), name
    active = [ROOT / "main.py", ROOT / "create_admin.py", ROOT / "cleanup_orphans.py"]
    # app/web/pages/pages et app/core/core sont d'anciennes copies jamais importées.
    active += [p for p in (ROOT / "app").rglob("*.py") if p.parent.name != p.parent.parent.name]
    for path in active:
        assert not re.search(r"^\s*(from|import) (jose|deep_translator)\b", path.read_text(encoding="utf-8"), re.M), path


def test_passlib_reste_sur_la_branche_verifiee():
    # La 1.9.5 vient d'un nouveau propriétaire : à vérifier avant de modifier ce test.
    lines = [
        line for content in requirements().values() for line in content.splitlines() if line.startswith("passlib")
    ]
    assert lines == ["passlib>=1.7.4,<1.8"]


@pytest.mark.parametrize("package, minimum", [
    ("PyJWT", (2, 15, 1)), ("python-multipart", (0, 0, 31)), ("requests", (2, 33, 0)),
    ("python-dotenv", (1, 2, 2)), ("pytest", (9, 0, 3)),
])
def test_les_versions_minimales_contiennent_les_correctifs(package, minimum):
    found = re.findall(rf"^{package}>=([0-9.]+)", "\n".join(requirements().values()), re.M)
    assert found
    for version in found:
        parts = tuple(int(x) for x in version.split("."))
        assert parts + (0,) * (3 - len(parts)) >= minimum
