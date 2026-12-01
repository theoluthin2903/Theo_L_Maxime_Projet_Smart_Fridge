"""Tests des points restants de l'audit : `python -m pytest`

Aucun email n'est envoyé : l'envoi est remplacé par une liste."""
import importlib
import os
import re
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.security import hash_password
from app.db.database import SessionLocal
from app.db.models import (
    AdminLogDB, FridgeItemDB, MealPlanConsumptionDB, MealPlanDB, NutritionIntakeDB,
    RecipeNutritionCacheDB, UserDB,
)
from app.web import data
from main import app

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "Frigo2026!Test"
WRONG = "MauvaisMdp1"


def new_email():
    return f"reste-{uuid.uuid4().hex[:8]}@example.test"


def new_client():
    return TestClient(app, follow_redirects=False)


def login(client, email, password=PASSWORD, ip=None):
    headers = {"X-Forwarded-For": ip} if ip else {}
    return client.post("/auth/login", json={"email": email, "password": password}, headers=headers)


def new_account(password=PASSWORD, admin=False):
    """Compte créé directement en base, comme un ancien compte, puis connecté."""
    email, client = new_email(), new_client()
    with SessionLocal() as db:
        user = UserDB(email=email, hashed_password=hash_password(password), is_admin=int(admin))
        db.add(user)
        db.commit()
        user_id = user.id
    assert login(client, email, password).status_code == 200
    return user_id, email, client


def get_user(user_id):
    with SessionLocal() as db:
        return db.get(UserDB, user_id)


# ─── Compteurs partagés ─────────────────────────────────────────────────────

def test_les_compteurs_sont_partages_entre_processus():
    from app.core import shared_limits

    key = uuid.uuid4().hex
    shared_limits.reserve([(key, 3)], 600, amount=2)
    code = (
        "import sys\nfrom app.core import shared_limits as s\n"
        "s.reserve([(sys.argv[1], 3)], 600)\n"
        "try:\n    s.reserve([(sys.argv[1], 3)], 600)\n"
        "except s.LimitReached as e:\n    print('refus', 0 < e.retry_after <= 600)\n"
    )
    result = subprocess.run([sys.executable, "-c", code, key], cwd=ROOT, capture_output=True, text=True)
    assert result.stdout.strip() == "refus True", result.stderr
    with pytest.raises(shared_limits.LimitReached):
        shared_limits.reserve([(key, 3)], 600)


def test_les_reservations_simultanees_respectent_la_limite():
    from app.core import shared_limits

    key = uuid.uuid4().hex

    def attempt(_):
        try:
            return bool(shared_limits.reserve([(key, 7)], 600))
        except shared_limits.LimitReached:
            return False

    with ThreadPoolExecutor(max_workers=10) as pool:
        assert sum(pool.map(attempt, range(30))) == 7


def test_un_refus_ne_consomme_rien_et_la_fenetre_expire(monkeypatch):
    from app.core import shared_limits

    clock = [1_000_000.0]
    monkeypatch.setattr(shared_limits, "_now", lambda: clock[0])
    wide, narrow = uuid.uuid4().hex, uuid.uuid4().hex
    first = shared_limits.reserve([(wide, 2), (narrow, 1)], 60)
    with pytest.raises(shared_limits.LimitReached):
        shared_limits.reserve([(wide, 2), (narrow, 1)], 60)
    shared_limits.reserve([(wide, 2)], 60)  # le refus n'a pas consommé « wide »
    shared_limits.release(first, reset=narrow)
    shared_limits.reserve([(wide, 2), (narrow, 1)], 60)
    with pytest.raises(shared_limits.LimitReached):
        shared_limits.reserve([(wide, 2)], 60)
    clock[0] += 60
    new = shared_limits.reserve([(wide, 2)], 60)
    shared_limits.release(first)  # l'ancienne fenêtre ne change pas la nouvelle
    shared_limits.reserve([(wide, 2)], 60)
    with pytest.raises(shared_limits.LimitReached):
        shared_limits.reserve([(wide, 2)], 60)
    assert new.amount == 1


def test_les_compteurs_ne_contiennent_pas_d_email():
    from app.db.models import RateCounterDB

    email = new_email()
    login(new_client(), email, WRONG)
    with SessionLocal() as db:
        keys = [x.key for x in db.query(RateCounterDB)]
    assert keys and all(re.fullmatch("[0-9a-f]{64}", key) for key in keys)


def test_avertissement_si_le_proxy_n_est_pas_declare(monkeypatch, capsys):
    from app.core import rate_limit

    monkeypatch.setattr(rate_limit, "_proxy_warning_shown", False)
    for _ in range(2):
        login(new_client(), new_email(), WRONG, ip="203.0.113.5")
    assert capsys.readouterr().out.count("TRUST_PROXY=1") == 1


# ─── Mots de passe (F5) ─────────────────────────────────────────────────────

@pytest.mark.parametrize("password, admin, forced", [
    ("court1", False, True), ("seulementdeslettres", False, True), ("Frigo2026", False, False),
    ("Frigo2026", True, True), (PASSWORD, True, False),
])
def test_un_mot_de_passe_trop_faible_doit_etre_change(password, admin, forced):
    _, _, client = new_account(password, admin)
    token = client.cookies["access_token"]
    api = new_client().get("/profile/me", headers={"Authorization": f"Bearer {token}"})
    if not forced:
        assert client.get("/").status_code == 200 and api.status_code == 200
        return
    for path in ("/", "/profile", "/fridge", "/admin", "/recipes/1/instructions"):
        assert client.get(path).headers["location"] == "/password", path
    assert client.post("/fridge", data={"name": "Lait", "quantity": 1}).headers["location"] == "/password"
    assert api.status_code == 403
    page = client.get("/password")
    assert page.status_code == 200 and "Changez-le pour continuer" in page.text
    assert client.get("/static/app.js").status_code == 200

    response = client.post("/password", data={
        "current_password": password, "new_password": "NouveauFrigo2026", "confirmation": "NouveauFrigo2026",
    })
    assert response.headers["location"] == "/profile?password=changed"
    assert client.get("/").status_code == 200
    # L'ancien jeton est révoqué.
    assert new_client().get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    if admin:
        assert client.get("/admin").status_code == 200


def change(client, current=PASSWORD, new="NouveauFrigo2026", confirmation=None):
    return client.post("/password", data={
        "current_password": current, "new_password": new, "confirmation": confirmation or new,
    })


def test_changement_de_mot_de_passe_refuse():
    _, email, client = new_account(admin=True)
    assert change(client, new="Frigo2026").status_code == 400  # admin : 12 caractères
    assert change(client, new=PASSWORD).status_code == 400
    assert change(client, confirmation="Autre2026!Frigo").status_code == 400
    assert change(client, current=WRONG).status_code == 400
    assert change(client, current="x" * 500).status_code == 400
    assert change(client).status_code == 429  # même avec le bon mot de passe
    assert login(new_client(), email).status_code == 200
    assert new_client().get("/password").headers["location"] == "/login"


def test_devenir_admin_demande_un_mot_de_passe_assez_long():
    weak_id, weak_email, _ = new_account("Frigo2026")
    strong_id, strong_email, _ = new_account()
    _, _, admin = new_account(admin=True)

    def promote(user_id, email):
        return admin.post(f"/admin/users/{user_id}/update", data={"email": email, "is_admin": "1"}).headers["location"]

    assert promote(weak_id, weak_email) == f"/admin/users/{weak_id}?error=promotion"
    assert not get_user(weak_id).is_admin
    assert "12 caractères" in admin.get(f"/admin/users/{weak_id}?error=promotion").text
    assert promote(strong_id, strong_email) == "/admin" and get_user(strong_id).is_admin
    admin.post(f"/admin/users/{weak_id}/password", data={"password": PASSWORD, "password_confirm": PASSWORD})
    assert promote(weak_id, weak_email) == "/admin" and get_user(weak_id).is_admin


def test_un_ancien_mot_de_passe_ne_rouvre_pas_de_session_pendant_un_changement():
    from app.core.session import open_session, set_password

    user_id, _, _ = new_account()
    with SessionLocal() as first, SessionLocal() as second:
        user = first.get(UserDB, user_id)
        user.password_level  # chargé avant le changement
        first.query(UserDB).filter(UserDB.id == user_id).update({"password_level": None})
        first.commit()
        first.refresh(user)
        other = second.get(UserDB, user_id)
        set_password(other, "NouveauFrigo2026")
        second.commit()
        assert open_session(first, user, PASSWORD, timedelta(hours=1)) is None


# ─── Comptes supprimés (M1) ─────────────────────────────────────────────────

def test_une_requete_en_cours_ne_recree_pas_de_donnees():
    from app.core.account_data import AccountDeletedError

    user_id, _, _ = new_account()
    _, _, admin = new_account(admin=True)
    with SessionLocal() as slow:
        slow.add(FridgeItemDB(user_id=user_id, name="Tardif"))
        admin.post(f"/admin/users/{user_id}/delete")
        with pytest.raises(AccountDeletedError):
            slow.commit()
    with SessionLocal() as slow:
        slow.add(AdminLogDB(admin_user_id=user_id, action="Produit ajouté au frigo", created_at="2026-01-01"))
        with pytest.raises(AccountDeletedError):
            slow.commit()
    with SessionLocal() as db:
        assert db.query(FridgeItemDB).filter(FridgeItemDB.user_id == user_id).count() == 0


def test_page_si_le_compte_disparait_pendant_la_requete(monkeypatch):
    from app.web.pages import fridge

    user_id, _, client = new_account()
    real_add = fridge.add_fridge_item

    def delete_then_add(*args, **kwargs):
        from app.core.account_data import delete_account
        with SessionLocal() as db:
            delete_account(db, user_id)
            db.commit()
        return real_add(*args, **kwargs)

    monkeypatch.setattr(fridge, "add_fridge_item", delete_then_add)
    response = client.post("/fridge", data={"name": "Lait", "quantity": 1})
    assert response.status_code == 303 and response.headers["location"] == "/login"


def test_suppression_et_ajouts_simultanes():
    user_id, _, client = new_account()
    _, _, admin = new_account(admin=True)

    def action(i):
        if i == 5:
            return admin.post(f"/admin/users/{user_id}/delete").status_code
        return client.post("/notifications/read-all").status_code if i % 2 else add(user_id)

    def add(uid):
        from app.core.account_data import AccountDeletedError
        try:
            with SessionLocal() as db:
                db.add(FridgeItemDB(user_id=uid, name="Lait"))
                db.commit()
        except AccountDeletedError:
            pass
        return 303

    with ThreadPoolExecutor(max_workers=10) as pool:
        assert set(pool.map(action, range(20))) <= {302, 303}
    with SessionLocal() as db:
        assert db.query(FridgeItemDB).filter(FridgeItemDB.user_id == user_id).count() == 0


def test_l_email_du_compte_supprime_disparait_du_journal():
    user_id, old_email, _ = new_account()
    other_id, other_email, _ = new_account()
    _, _, admin = new_account(admin=True)
    renamed = new_email()
    admin.post(f"/admin/users/{user_id}/update", data={"email": renamed})
    admin.post(f"/admin/users/{user_id}/delete")
    with SessionLocal() as db:
        logs = [(x.action, x.target, x.details or "") for x in db.query(AdminLogDB)]
    text = " ".join(details for _, _, details in logs)
    assert old_email not in text and renamed not in text
    assert other_email in text
    assert ("Utilisateur supprimé", f"#{user_id}", "Compte supprimé") in logs


def run_cleanup(monkeypatch, capsys, *options):
    script = importlib.import_module("cleanup_orphans")
    monkeypatch.setattr("sys.argv", ["cleanup_orphans.py", *options])
    script.main()
    return capsys.readouterr().out


def test_nettoyage_des_anciennes_donnees(monkeypatch, capsys):
    from sqlalchemy import insert

    ghost, ghost_email = 900_000_000, new_email()
    user_id, email, _ = new_account()
    with SessionLocal() as db:
        # Insertion directe, comme avant la protection.
        for uid in (ghost, user_id):
            db.execute(insert(FridgeItemDB.__table__).values(user_id=uid, name="Lait"))
        db.execute(insert(AdminLogDB.__table__), [
            {"admin_user_id": ghost, "action": "Produit ajouté au frigo", "target": "Lait", "details": "perso", "created_at": "x"},
            {"admin_user_id": user_id, "action": "Utilisateur supprimé", "target": f"#{ghost}", "details": ghost_email, "created_at": "x"},
        ])
        db.commit()

    def state():
        with SessionLocal() as db:
            items = {x.user_id for x in db.query(FridgeItemDB).filter(FridgeItemDB.user_id.in_([ghost, user_id]))}
            text = " ".join((x.details or "") + str(x.admin_user_id) for x in db.query(AdminLogDB))
        return items, str(ghost) in text, ghost_email in text, email in text

    assert "Rien n'a été supprimé" in run_cleanup(monkeypatch, capsys)
    assert state() == ({ghost, user_id}, True, True, True)
    assert "nettoyée" in run_cleanup(monkeypatch, capsys, "--apply")
    assert state() == ({user_id}, False, False, True)
    assert "Aucune donnée" in run_cleanup(monkeypatch, capsys)
    with pytest.raises(SystemExit):
        run_cleanup(monkeypatch, capsys, "--aply")


# ─── Emails (F6, M5) ────────────────────────────────────────────────────────

@pytest.fixture
def mails(monkeypatch):
    from app.core import mailer

    sent = []
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_FROM", "frigo@example.test")
    monkeypatch.setenv("APP_BASE_URL", "https://frigo.example.test/")
    monkeypatch.setattr(mailer, "send", lambda to, subject, body: sent.append((to, body)))
    return sent


def register(email, password=PASSWORD):
    return new_client().post("/auth/register", json={"email": email, "password": password})


def token_in(mail, path):
    return re.search(rf"https://frigo\.example\.test{path}#token=(\S+)", mail[1]).group(1)


def verify(token, password=PASSWORD):
    return new_client().post("/auth/verify-email", json={"token": token, "password": password})


def test_l_inscription_ne_revele_plus_les_comptes(mails):
    _, existing, _ = new_account()
    fresh = new_email()
    known, unknown = register(existing), register(fresh)
    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json() and "access_token" not in known.json()
    assert [to for to, _ in mails] == [existing, fresh]
    assert "#token=" not in mails[0][1]
    # Avant la confirmation, la connexion répond comme pour un compte inconnu.
    assert login(new_client(), fresh).status_code == 400


def test_le_compte_est_cree_apres_confirmation(mails):
    email = new_email()
    register(email)
    token = token_in(mails[0], "/verify-email")
    assert verify(token, WRONG).status_code == 400  # le lien seul ne suffit pas
    assert login(new_client(), email).status_code == 400
    assert verify(token).status_code == 200
    assert login(new_client(), email).status_code == 200
    assert verify(token).status_code == 400  # lien utilisable une seule fois


def test_une_autre_inscription_n_invalide_pas_la_premiere(mails):
    email = new_email()
    register(email)
    register(email, "AutrePersonne2026")
    assert verify(token_in(mails[0], "/verify-email")).status_code == 200
    assert verify(token_in(mails[1], "/verify-email"), "AutrePersonne2026").status_code == 400
    assert login(new_client(), email).status_code == 200


def test_confirmation_limitee_et_expiree(mails, monkeypatch):
    from app.routers import auth

    register(new_email())
    token = token_in(mails[0], "/verify-email")
    for _ in range(5):
        assert verify(token, WRONG).status_code == 400
    assert verify(token).status_code == 429

    register(new_email())
    now = auth.time.time()
    monkeypatch.setattr(auth.time, "time", lambda: now + auth.REGISTRATION_LINK_SECONDS + 1)
    assert verify(token_in(mails[1], "/verify-email")).status_code == 400


def test_le_jeton_d_inscription_n_est_pas_enregistre_en_clair(mails):
    from app.db.models import PendingRegistrationDB

    register(new_email())
    token = token_in(mails[0], "/verify-email")
    with SessionLocal() as db:
        rows = list(db.query(PendingRegistrationDB))
        assert rows and all(token not in (r.token_hash, r.hashed_password) for r in rows)


def test_le_nombre_d_emails_par_adresse_est_limite(mails):
    email = new_email()
    assert {register(email).status_code for _ in range(8)} == {202}
    assert len(mails) == 5


def test_un_lien_par_email_debloque_un_nouvel_appareil(mails, monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    from app.core import rate_limit

    monkeypatch.setattr(rate_limit, "MAX_EMAIL_FAILURES", 3)
    _, email, _ = new_account()
    for i in range(3):
        login(new_client(), email, WRONG, ip=f"203.0.113.{i}")
    device = new_client()
    assert login(device, email, ip="198.51.100.4").status_code == 429

    known = device.post("/auth/device-link", json={"email": email})
    unknown = device.post("/auth/device-link", json={"email": new_email()})
    assert known.status_code == unknown.status_code == 202 and known.json() == unknown.json()
    assert [to for to, _ in mails] == [email]
    token = token_in(mails[0], "/trust-device")
    # Le lien ne connecte pas : il faut toujours le mot de passe.
    assert new_client().get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert device.post("/auth/trust-device", json={"token": token + "x"}).status_code == 400
    assert device.post("/auth/trust-device", json={"token": token}).status_code == 200
    assert login(device, email, WRONG, ip="198.51.100.4").status_code == 400
    assert login(device, email, ip="198.51.100.4").status_code == 200


def test_un_meme_lien_d_appareil_garde_un_seul_compteur(mails):
    _, email, _ = new_account()
    new_client().post("/auth/device-link", json={"email": email})
    token = token_in(mails[0], "/trust-device")
    codes = []
    for _ in range(6):
        device = new_client()  # nouveau cookie à chaque essai
        device.post("/auth/trust-device", json={"token": token})
        codes.append(login(device, email, WRONG).status_code)
    assert codes == [400] * 5 + [429]


def test_les_liens_sont_desactives_sans_reglage_smtp():
    email = new_email()
    response = register(email)
    assert response.status_code == 200 and "access_token" in response.json()
    assert new_client().post("/auth/device-link", json={"email": email}).status_code == 404
    assert "device-link" not in new_client().get("/login").text


def test_pages_des_liens(mails):
    for path in ("/verify-email", "/trust-device"):
        page = new_client().get(path)
        assert page.status_code == 200 and "data-with-token" in page.text
    assert 'data-json-form="/auth/device-link"' in new_client().get("/login").text


def test_un_echec_d_envoi_reste_neutre_et_discret(mails, monkeypatch, capsys):
    from app.core import mailer

    def broken(*_):
        raise OSError("serveur secret.example.test")

    monkeypatch.setattr(mailer, "send", broken)
    email = new_email()
    assert register(email).status_code == 202
    out = capsys.readouterr().out
    assert "Envoi impossible" in out and email not in out and "secret" not in out and "token" not in out


@pytest.mark.parametrize("settings, valid", [
    ({}, True),
    ({"SMTP_HOST": "x"}, False),
    ({"SMTP_HOST": "x", "SMTP_FROM": "a@b.test", "APP_BASE_URL": "http://frigo.test"}, False),
    ({"SMTP_HOST": "x", "SMTP_FROM": "a@b.test", "APP_BASE_URL": "http://localhost:8000"}, True),
    ({"SMTP_HOST": "x", "SMTP_FROM": "a@b.test", "APP_BASE_URL": "https://frigo.test", "SMTP_SECURITY": "aucune"}, False),
    ({"SMTP_HOST": "x", "SMTP_FROM": "a@b.test", "APP_BASE_URL": "https://frigo.test", "SMTP_PORT": "abc"}, False),
])
def test_reglages_smtp(monkeypatch, settings, valid):
    from app.core import mailer

    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    if valid:
        mailer.check_configuration()
    else:
        with pytest.raises(RuntimeError):
            mailer.check_configuration()


@pytest.mark.parametrize("security", ["starttls", "ssl"])
def test_l_envoi_est_toujours_chiffre(monkeypatch, security):
    from app.core import mailer

    steps = []

    class FakeServer:
        def __init__(self, host, port, timeout, context=None):
            steps.append(("connexion", port, timeout > 0, context is not None))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def starttls(self, context):
            steps.append("starttls")

        def login(self, user, password):
            steps.append("login")

        def send_message(self, message):
            steps.append(message["To"])

    for name, value in {"SMTP_HOST": "h", "SMTP_FROM": "a@b.test", "SMTP_USER": "u",
                        "SMTP_PASSWORD": "p", "SMTP_SECURITY": security}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeServer)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeServer)
    mailer.send("x@example.test", "Sujet", "Texte")
    if security == "ssl":
        assert steps == [("connexion", 465, True, True), "login", "x@example.test"]
    else:
        assert steps == [("connexion", 587, True, False), "starttls", "login", "x@example.test"]


# ─── Planning, traduction et domaines ───────────────────────────────────────

def test_un_repas_mange_ne_peut_plus_etre_recree():
    user_id, _, client = new_account()
    with SessionLocal() as db:
        db.merge(RecipeNutritionCacheDB(meal_id="4343", recipe_name="Plat", calories=100, updated_at="x"))
        db.commit()
    slot = {"plan_date": "2026-01-05", "meal_type": "lunch"}
    client.post("/planner/save", data={**slot, "recipe_value": "4343|Plat"})
    with SessionLocal() as db:
        plan_id = db.query(MealPlanDB).filter(MealPlanDB.user_id == user_id).one().id
    client.post("/planner/consume", data={"plan_id": plan_id, "consumed_percent": 50})

    for path, form in (("/planner/delete", slot), ("/planner/save", {**slot, "recipe_value": "12|Autre"})):
        assert client.post(path, data=form).headers["location"].endswith("&locked=1")
    with SessionLocal() as db:
        plan = db.query(MealPlanDB).filter(MealPlanDB.user_id == user_id).one()
        assert (plan.id, plan.meal_id) == (plan_id, "4343")
        assert db.query(NutritionIntakeDB).filter(NutritionIntakeDB.user_id == user_id).count() == 1
        assert db.query(MealPlanConsumptionDB).filter(MealPlanConsumptionDB.user_id == user_id).count() == 1
    page = client.get("/planner", params={"start": "2026-01-05", "locked": "1"}).text
    assert "déjà été mangé" in page
    # Un autre créneau reste modifiable.
    other = {"plan_date": "2026-01-06", "meal_type": "lunch"}
    client.post("/planner/save", data={**other, "recipe_value": "4343|Plat"})
    assert "locked" not in client.post("/planner/delete", data=other).headers["location"]


class Translation:
    def __init__(self, status, text):
        self.payload = {"responseStatus": status, "responseData": {"translatedText": text}}

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


def test_la_traduction_a_un_delai_maximal(monkeypatch):
    calls = []

    def get(url, params=None, timeout=None):
        calls.append((url, params["langpair"], timeout))
        return Translation(200, "Mélanger.")

    monkeypatch.setattr(data.requests, "get", get)
    assert data._translate_instructions_fr("Mix.") == "Mélanger."
    assert calls[0][0].startswith("https://") and calls[0][1] == "en-GB|fr-FR" and 0 < calls[0][2] <= 10


def test_une_traduction_trop_longue_s_arrete(monkeypatch):
    clock, calls = [0.0], []

    def slow(*_, **__):
        calls.append(1)
        clock[0] += 9
        return Translation("200", "ok")

    monkeypatch.setattr(data.requests, "get", slow)
    monkeypatch.setattr(data.time, "monotonic", lambda: clock[0])
    text = "Mix everything together. " * 200
    assert data._translate_instructions_fr(text) == text.strip()
    assert len(calls) <= 4


@pytest.mark.parametrize("status, text", [(429, "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS"), ("403", "x"), (200, "")])
def test_un_message_d_erreur_n_est_pas_pris_pour_une_traduction(monkeypatch, status, text):
    monkeypatch.setattr(data.requests, "get", lambda *_, **__: Translation(status, text))
    assert data._translate_instructions_fr("Mix.") == "Mix."


def test_domaines_filtres_par_defaut():
    env = {**os.environ, "ALLOWED_HOSTS": ""}
    code = (
        "from fastapi.testclient import TestClient\nfrom main import app\n"
        "for host in ('localhost', '127.0.0.1:8000', 'theol-smartfridgeapp.osc-fr1.scalingo.io', 'pirate.test', 'testserver'):\n"
        "    print(TestClient(app).get('/login', headers={'Host': host}).status_code)\n"
    )
    result = subprocess.run([sys.executable, "-W", "ignore", "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.stdout.split() == ["200", "200", "200", "400", "400"], result.stderr
