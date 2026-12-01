"""Tests des sessions et de la suppression de compte : `python -m pytest`"""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from app.core.jwt import create_access_token
from app.db.database import Base, SessionLocal, engine, ensure_user_profile_columns
from app.db.models import AdminLogDB, NutritionIntakeDB, RecipeNutritionCacheDB, UserDB
from main import app

PASSWORD = "Frigo2026!Test"  # assez long pour un compte administrateur
NEW_PASSWORD = "Nouveau2026!"


def new_account(admin=False):
    """Crée un compte et renvoie (id, email, client connecté, jeton)."""
    email = f"session-{uuid.uuid4().hex[:8]}@example.test"
    client = TestClient(app, follow_redirects=False)
    assert client.post("/auth/register", json={"email": email, "password": PASSWORD}).status_code == 200
    with SessionLocal() as db:
        user = db.query(UserDB).filter(UserDB.email == email).one()
        user_id = user.id
        user.is_admin = 1 if admin else 0
        db.commit()
    token = login(client, email).json()["access_token"]
    return user_id, email, client, token


def login(client, email, password=PASSWORD):
    return client.post("/auth/login", json={"email": email, "password": password})


def with_cookie(token):
    return TestClient(app, follow_redirects=False, cookies={"access_token": token})


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def consume(client):
    with SessionLocal() as db:
        db.merge(RecipeNutritionCacheDB(meal_id="1", recipe_name="Plat", calories=100, updated_at="2026-01-01"))
        db.commit()
    return client.post("/recipes/consume", data={
        "meal_id": "1", "consumed_percent": 50, "request_key": uuid.uuid4().hex,
    })


def intake_count(user_id):
    with SessionLocal() as db:
        return db.query(NutritionIntakeDB).filter(NutritionIntakeDB.user_id == user_id).count()


def assert_token_refused(token, user_id):
    """Le jeton est refusé partout : API, pages GET, formulaires, cookie ou en-tête."""
    client = with_cookie(token)
    anonymous = TestClient(app, follow_redirects=False)
    assert anonymous.get("/auth/me", headers=bearer(token)).status_code == 401
    assert anonymous.get("/profile/me", headers=bearer(token)).status_code == 401
    for path in ("/", "/planner", "/notifications"):
        response = client.get(path)
        assert response.status_code == 302 and response.headers["location"] == "/login", path
    for path in ("/nutrition", "/profile", "/alerts", "/recipes"):
        page = client.get(path)
        assert page.status_code == 200 and "Se déconnecter" not in page.text, path
    before = intake_count(user_id)
    assert consume(client).headers["location"] == "/login"
    assert anonymous.post("/fridge/next-day", headers=bearer(token)).headers["location"] == "/login"
    assert intake_count(user_id) == before


# ─── Révocation (M2) ────────────────────────────────────────────────────────

def test_session_valide_acceptee_par_cookie_et_par_en_tete():
    user_id, _, client, token = new_account()
    assert client.get("/").status_code == 200
    assert "Se déconnecter" in client.get("/profile").text
    assert client.get("/auth/me", headers=bearer(token)).json()["id"] == user_id
    assert consume(client).headers["location"] == "/nutrition?added=1"
    assert intake_count(user_id) == 1


def test_jeton_d_inscription_utilisable():
    email = f"session-{uuid.uuid4().hex[:8]}@example.test"
    client = TestClient(app)
    token = client.post("/auth/register", json={"email": email, "password": PASSWORD}).json()["access_token"]
    assert client.get("/auth/me", headers=bearer(token)).json()["email"] == email


def test_deconnexion_revoque_tous_les_jetons_du_compte():
    user_id, email, client, token = new_account()
    _, _, other_client, _ = new_account()
    second_token = login(TestClient(app), email).json()["access_token"]

    response = client.post("/logout")
    assert response.headers["location"] == "/login"
    assert 'access_token=""' in response.headers["set-cookie"]
    assert_token_refused(token, user_id)
    assert_token_refused(second_token, user_id)

    # Le compte peut se reconnecter, et les autres comptes restent connectés.
    assert login(client, email).status_code == 200
    assert client.get("/").status_code == 200
    assert other_client.get("/").status_code == 200


def test_deconnexion_avec_un_ancien_jeton_efface_le_cookie_sans_revoquer_la_session_actuelle():
    _, email, client, old_token = new_account()
    client.post("/logout")
    assert login(client, email).status_code == 200

    response = with_cookie(old_token).post("/logout")
    assert 'access_token=""' in response.headers["set-cookie"]
    assert client.get("/").status_code == 200


def test_reinitialisation_du_mot_de_passe_revoque_les_jetons():
    user_id, email, client, token = new_account()
    _, _, admin, _ = new_account(admin=True)
    response = admin.post(f"/admin/users/{user_id}/password", data={
        "password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD,
    })
    assert response.headers["location"] == "/admin"
    assert_token_refused(token, user_id)
    assert login(client, email, NEW_PASSWORD).status_code == 200
    assert client.get("/").status_code == 200
    assert admin.get("/admin").status_code == 200


def test_create_admin_revoque_les_jetons(monkeypatch):
    import create_admin

    user_id, email, _, token = new_account()
    monkeypatch.setattr("sys.argv", ["create_admin.py", email])
    monkeypatch.setattr("getpass.getpass", lambda *_: NEW_PASSWORD)
    create_admin.main()
    assert_token_refused(token, user_id)


@pytest.mark.parametrize("session", [None, "", "inconnue", 123, ["liste"]])
def test_jeton_sans_session_valide_refuse(session):
    user_id, _, _, _ = new_account()
    claims = {"sub": str(user_id)}
    if session is not None:
        claims["sid"] = session
    assert_token_refused(create_access_token(claims), user_id)


def test_ancien_compte_sans_cle_de_session():
    """Compte créé avant la mise à jour : jeton refusé, puis reconnexion possible."""
    user_id, email, client, token = new_account()
    with SessionLocal() as db:
        db.query(UserDB).filter(UserDB.id == user_id).update({"session_key": None})
        db.commit()
    assert_token_refused(token, user_id)
    assert_token_refused(create_access_token({"sub": str(user_id), "sid": None}), user_id)
    assert login(client, email).status_code == 200
    assert client.get("/").status_code == 200
    # Une seconde connexion garde la première session ouverte.
    assert login(TestClient(app), email).status_code == 200
    assert client.get("/").status_code == 200


def test_mise_a_jour_des_colonnes_repetable():
    ensure_user_profile_columns()
    ensure_user_profile_columns()
    assert "session_key" in {c["name"] for c in inspect(engine).get_columns("users")}


# ─── Suppression de compte (M1) ─────────────────────────────────────────────

def user_tables():
    return [t for t in Base.metadata.sorted_tables if "user_id" in t.c]


def sample_value(column):
    if column.type.python_type in (int, float):
        return 1
    return uuid.uuid4().hex


def fill_all_tables(user_id):
    with SessionLocal() as db:
        for table in user_tables():
            values = {c.name: sample_value(c) for c in table.c if not c.primary_key}
            values["user_id"] = user_id
            db.execute(table.insert().values(**values))
        db.commit()


def rows_per_table(user_id):
    with SessionLocal() as db:
        return {t.name: db.query(t).filter(t.c.user_id == user_id).count() for t in user_tables()}


def add_logs(user_id, *actions):
    with SessionLocal() as db:
        for action in actions:
            db.add(AdminLogDB(admin_user_id=user_id, action=action, details="note privée", created_at="2026-01-01"))
        db.commit()


def log_actions(user_id):
    with SessionLocal() as db:
        return {x.action for x in db.query(AdminLogDB).filter(AdminLogDB.admin_user_id == user_id)}


def test_suppression_efface_toutes_les_donnees_du_compte_seulement():
    user_id, _, _, token = new_account()
    other_id, _, other_client, _ = new_account()
    _, _, admin, _ = new_account(admin=True)
    for uid in (user_id, other_id):
        fill_all_tables(uid)
        add_logs(uid, "Produit ajouté au frigo", "Passage à la journée suivante", "Utilisateur modifié")
    assert len(user_tables()) >= 8
    assert set(rows_per_table(user_id).values()) == {1}

    assert admin.post(f"/admin/users/{user_id}/delete").headers["location"] == "/admin"

    assert set(rows_per_table(user_id).values()) == {0}
    assert set(rows_per_table(other_id).values()) == {1}
    # L'activité personnelle est effacée, les actions d'administration sont gardées.
    assert log_actions(user_id) == {"Compte créé", "Utilisateur modifié"}
    assert {"Produit ajouté au frigo", "Passage à la journée suivante"} <= log_actions(other_id)
    assert_token_refused(token, user_id)


def test_ancien_jeton_refuse_meme_si_l_id_est_reutilise():
    user_id, _, _, token = new_account()
    _, _, admin, _ = new_account(admin=True)
    admin.post(f"/admin/users/{user_id}/delete")
    with SessionLocal() as db:  # id imposé : le cas est testé quelle que soit la base
        db.add(UserDB(id=user_id, email=f"reprise-{uuid.uuid4().hex[:8]}@example.test", is_admin=1))
        db.commit()
    assert_token_refused(token, user_id)
    assert with_cookie(token).get("/admin").headers["location"] == "/"


def test_nouvelle_base_sqlite_ne_reutilise_pas_les_ids():
    _, _, admin, _ = new_account(admin=True)
    last_id, _, _, _ = new_account()
    admin.post(f"/admin/users/{last_id}/delete")
    next_id, _, _, _ = new_account()
    assert next_id > last_id


def test_echec_de_suppression_ne_laisse_pas_un_compte_a_moitie_supprime(monkeypatch):
    from app.web.pages import admin as admin_page

    user_id, _, _, token = new_account()
    _, _, admin, _ = new_account(admin=True)
    fill_all_tables(user_id)

    def broken_log(*args, **kwargs):
        raise RuntimeError("panne simulée")

    monkeypatch.setattr(admin_page, "log_action", broken_log)
    with pytest.raises(RuntimeError):
        admin.post(f"/admin/users/{user_id}/delete")
    assert set(rows_per_table(user_id).values()) == {1}
    assert TestClient(app).get("/auth/me", headers=bearer(token)).status_code == 200
