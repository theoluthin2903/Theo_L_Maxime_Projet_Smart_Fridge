"""Tests de M5 et F1 à F9 : `python -m pytest`"""
import importlib
import math
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import main
from app.core import rate_limit
from app.db.database import SessionLocal
from app.db.models import (
    AdminLogDB, AppDateDB, DailyLogDB, FridgeItemDB, MealPlanDB, NotificationDB,
    NutritionIntakeDB, RecipeLeftoverDB, RecipeNutritionCacheDB, UserDB,
)
from main import app

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "Frigo2026!Test"  # assez long pour un compte administrateur
WRONG = "MauvaisMdp1"
PROFILE = {"age": 30, "sex": "male", "weight": 70, "height": 175, "activity": "light", "goal": "gain"}
PAGES = ("/", "/profile", "/nutrition", "/alerts", "/notifications", "/planner", "/fridge", "/recipes")


def new_client():
    return TestClient(app, follow_redirects=False, raise_server_exceptions=False)


def login(client, email, password=PASSWORD, ip=None):
    headers = {"X-Forwarded-For": ip} if ip else {}
    return client.post("/auth/login", json={"email": email, "password": password}, headers=headers)


def new_account(admin=False):
    email = f"durci-{uuid.uuid4().hex[:8]}@example.test"
    client = new_client()
    assert client.post("/auth/register", json={"email": email, "password": PASSWORD}).status_code == 200
    with SessionLocal() as db:
        user = db.query(UserDB).filter(UserDB.email == email).one()
        user.is_admin = 1 if admin else 0
        user_id = user.id
        db.commit()
    token = login(client, email).json()["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"
    return user_id, email, client


def count(model, user_id):
    with SessionLocal() as db:
        return db.query(model).filter(model.user_id == user_id).count()


def in_parallel(action, times=10):
    with ThreadPoolExecutor(max_workers=times) as pool:
        return list(pool.map(lambda _: action(), range(times)))


def cache_recipe(meal_id="4242", calories=400):
    with SessionLocal() as db:
        db.merge(RecipeNutritionCacheDB(
            meal_id=meal_id, recipe_name="Plat serveur", calories=calories,
            proteines=40, glucides=20, lipides=10, updated_at="2026-01-01",
        ))
        db.commit()
    return meal_id


def consume(client, meal_id, percent="50", key=None, **extra):
    return client.post("/recipes/consume", data={
        "meal_id": meal_id, "consumed_percent": percent, "request_key": key or uuid.uuid4().hex, **extra,
    })


# ─── M5 : blocage de connexion ──────────────────────────────────────────────

def test_un_tiers_ne_bloque_pas_un_appareil_deja_utilise(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    _, email, owner = new_account()
    for i in range(rate_limit.MAX_EMAIL_FAILURES):
        assert login(new_client(), email, WRONG, ip=f"203.0.113.{i}").status_code == 400
    # La protection contre une attaque répartie sur plusieurs adresses est gardée…
    assert login(new_client(), email, ip="198.51.100.1").status_code == 429
    # … mais le titulaire se connecte depuis son appareil, même s'il partage l'adresse.
    assert login(owner, email, ip="203.0.113.1").status_code == 200


def test_quelques_echecs_ailleurs_ne_bloquent_pas_un_nouvel_appareil(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    _, email, _ = new_account()
    for _ in range(rate_limit.MAX_PAIR_FAILURES):
        login(new_client(), email, WRONG, ip="203.0.113.9")
    assert login(new_client(), email, ip="203.0.113.9").status_code == 429
    assert login(new_client(), email, ip="198.51.100.9").status_code == 200


def test_un_appareil_connu_reste_limite():
    _, email, owner = new_account()
    for _ in range(rate_limit.MAX_DEVICE_FAILURES):
        assert login(owner, email, WRONG).status_code == 400
    assert login(owner, email).status_code == 429


def test_le_cookie_d_appareil_ne_vaut_que_pour_son_compte(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    _, email, _ = new_account()
    _, _, attacker = new_account()
    for _ in range(rate_limit.MAX_PAIR_FAILURES):
        login(attacker, email, WRONG, ip="203.0.113.50")
    assert login(attacker, email, WRONG, ip="203.0.113.50").status_code == 429


def test_le_cookie_d_appareil_ne_connecte_personne():
    _, email, client = new_account()
    cookie = login(client, email).headers.get_list("set-cookie")
    device = next(c for c in cookie if c.startswith("known_device="))
    assert "httponly" in device.lower() and "path=/auth/login" in device.lower() and email not in device
    token = device.split("=", 1)[1].split(";")[0]
    assert new_client().get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_les_tentatives_simultanees_ne_depassent_pas_la_limite():
    _, email, _ = new_account()
    codes = in_parallel(lambda: login(new_client(), email, WRONG).status_code)
    assert codes.count(400) == rate_limit.MAX_PAIR_FAILURES
    assert codes.count(429) == len(codes) - rate_limit.MAX_PAIR_FAILURES


def test_une_connexion_reussie_ne_compte_pas_comme_un_echec():
    _, email, _ = new_account()
    for _ in range(rate_limit.MAX_PAIR_FAILURES + 2):
        assert login(new_client(), email).status_code == 200


# ─── F1 : profil ────────────────────────────────────────────────────────────

BAD_PROFILES = [
    {"age": 0}, {"age": 10 ** 30}, {"weight": -5}, {"weight": "inf"}, {"weight": "nan"},
    {"height": 100000}, {"sex": "autre"}, {"activity": "x"}, {"goal": "x"},
]


@pytest.mark.parametrize("bad", BAD_PROFILES)
def test_profil_invalide_refuse_par_le_formulaire_l_api_et_l_admin(bad):
    user_id, email, client = new_account()
    _, _, admin = new_account(admin=True)
    assert client.put("/profile/me", json=PROFILE).status_code == 200

    page = client.post("/profile", data={**PROFILE, **bad})
    assert page.status_code == 400 and "invalide" in page.text
    assert client.put("/profile/me", json={**PROFILE, **bad}).status_code == 422
    response = admin.post(f"/admin/users/{user_id}/update", data={"email": email, **PROFILE, **bad})
    assert response.headers["location"] == f"/admin/users/{user_id}?error=profile"
    stored = client.get("/profile/me").json()
    assert {key: stored[key] for key in PROFILE} == PROFILE


def test_profil_valide_enregistre_par_le_formulaire():
    _, _, client = new_account()
    assert "succès" in client.post("/profile", data=PROFILE).text
    assert client.get("/profile/me").json()["nutrition"]["target_calories"] > 1200


@pytest.mark.parametrize("column, value", [("weight", math.inf), ("height", -math.inf), ("weight", -70.0), ("age", -3)])
def test_un_ancien_profil_invalide_ne_casse_plus_les_pages(column, value):
    user_id, _, client = new_account()
    client.put("/profile/me", json=PROFILE)
    with SessionLocal() as db:
        db.execute(text(f"UPDATE users SET {column} = :v WHERE id = :id"), {"v": value, "id": user_id})
        db.commit()
    for path in PAGES + ("/profile/me",):
        assert client.get(path).status_code == 200, path
    assert "nutrition" not in client.get("/profile/me").json()


# ─── F2 : apports ───────────────────────────────────────────────────────────

def test_les_valeurs_de_l_apport_viennent_du_serveur():
    user_id, _, client = new_account()
    response = consume(client, cache_recipe(), calories="-999", recipe_name="Faux nom")
    assert response.headers["location"] == "/nutrition?added=1"
    with SessionLocal() as db:
        intake = db.query(NutritionIntakeDB).filter(NutritionIntakeDB.user_id == user_id).one()
        leftover = db.query(RecipeLeftoverDB).filter(RecipeLeftoverDB.user_id == user_id).one()
        assert (intake.recipe_name, intake.calories) == ("Plat serveur", 200)
        assert leftover.calories_remaining == 200


@pytest.mark.parametrize("percent", ["nan", "inf", "-1", "0", "101", "abc"])
def test_pourcentage_invalide_refuse(percent):
    user_id, _, client = new_account()
    assert consume(client, cache_recipe(), percent).status_code == 422
    assert client.post("/planner/consume", data={"plan_id": 1, "consumed_percent": percent}).status_code == 422
    assert count(NutritionIntakeDB, user_id) == 0


@pytest.mark.parametrize("meal_id", ["999999999", "abc"])
def test_recette_sans_valeurs_connues_refusee(meal_id):
    user_id, _, client = new_account()
    assert consume(client, meal_id).headers["location"] == "/recipes?error=nutrition"
    assert count(NutritionIntakeDB, user_id) == 0


def test_double_envoi_compte_une_fois_mais_remanger_est_possible():
    user_id, _, client = new_account()
    meal_id, key = cache_recipe(), uuid.uuid4().hex
    assert {r.status_code for r in in_parallel(lambda: consume(client, meal_id, key=key), 5)} == {303}
    assert count(NutritionIntakeDB, user_id) == 1
    consume(client, meal_id)
    assert count(NutritionIntakeDB, user_id) == 2


def test_cle_d_envoi_obligatoire():
    _, _, client = new_account()
    data = {"meal_id": cache_recipe(), "consumed_percent": 50}
    assert client.post("/recipes/consume", data=data).status_code == 422
    assert client.post("/recipes/consume", data={**data, "request_key": "x"}).status_code == 422


def test_un_ancien_apport_infini_ne_casse_plus_les_pages():
    user_id, _, client = new_account()
    client.put("/profile/me", json=PROFILE)
    consume(client, cache_recipe())
    with SessionLocal() as db:
        db.execute(text("UPDATE nutrition_intakes SET calories = :v WHERE user_id = :id"), {"v": math.inf, "id": user_id})
        db.execute(text("UPDATE recipe_leftovers SET calories_remaining = :v WHERE user_id = :id"), {"v": math.inf, "id": user_id})
        db.commit()
    for path in PAGES:
        assert client.get(path).status_code == 200, path


# ─── F3 : requêtes simultanées ──────────────────────────────────────────────

def test_un_reste_n_est_mange_qu_une_fois():
    user_id, _, client = new_account()
    consume(client, cache_recipe())
    with SessionLocal() as db:
        leftover_id = db.query(RecipeLeftoverDB).filter(RecipeLeftoverDB.user_id == user_id).one().id
    responses = in_parallel(lambda: client.post("/recipes/leftover/consume", data={"leftover_id": leftover_id}))
    assert {r.status_code for r in responses} == {303}
    assert count(NutritionIntakeDB, user_id) == 2
    assert count(RecipeLeftoverDB, user_id) == 0


def test_jour_suivant_simultane_reste_coherent():
    user_id, _, client = new_account()
    responses = in_parallel(lambda: client.post("/fridge/next-day"))
    assert {r.status_code for r in responses} == {303}
    advanced = sum("next_day=1" in r.headers["location"] for r in responses)
    assert advanced >= 1
    with SessionLocal() as db:
        current = db.query(AppDateDB).filter(AppDateDB.user_id == user_id).one().current_date
        logged = [x.log_date for x in db.query(DailyLogDB).filter(DailyLogDB.user_id == user_id)]
    assert current == (date.today() + timedelta(days=advanced)).isoformat()
    assert len(logged) == len(set(logged)) == advanced


def test_jour_suivant_repare_une_date_enregistree_invalide():
    user_id, _, client = new_account()
    with SessionLocal() as db:
        db.add(AppDateDB(user_id=user_id, current_date="n'importe quoi"))
        db.commit()
    assert "next_day=1" in client.post("/fridge/next-day").headers["location"]
    assert count(DailyLogDB, user_id) == 1


def test_inscriptions_simultanees_avec_le_meme_email():
    email = f"durci-{uuid.uuid4().hex[:8]}@example.test"
    codes = in_parallel(lambda: new_client().post(
        "/auth/register", json={"email": email, "password": PASSWORD}).status_code, 5)
    assert sorted(codes) == [200, 400, 400, 400, 400]


def test_alertes_identiques_et_simultanees():
    user_id, _, client = new_account()
    today = date.today().isoformat()
    with SessionLocal() as db:
        db.add_all([FridgeItemDB(user_id=user_id, name="Lait", expiration_date=today) for _ in range(2)])
        db.commit()
    assert {r.status_code for r in in_parallel(lambda: client.get("/notifications"))} == {200}
    client.get("/notifications")
    assert count(NotificationDB, user_id) == 1


def test_planning_simultane():
    user_id, _, client = new_account()
    meal_id = cache_recipe()
    form = {"plan_date": "2026-01-05", "meal_type": "lunch", "recipe_value": f"{meal_id}|Plat"}
    assert {r.status_code for r in in_parallel(lambda: client.post("/planner/save", data=form))} == {303}
    with SessionLocal() as db:
        plan_id = db.query(MealPlanDB).filter(MealPlanDB.user_id == user_id).one().id
    eat = {"plan_id": plan_id, "consumed_percent": 50}
    assert {r.status_code for r in in_parallel(lambda: client.post("/planner/consume", data=eat))} == {303}
    assert count(NutritionIntakeDB, user_id) == 1


# ─── F4 : entrées bornées ───────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [
    {"quantity": -5}, {"quantity": 0}, {"quantity": 2 ** 63}, {"category": "c" * 101},
    {"notes": "n" * 501}, {"expiration_date": "demain"}, {"expiration_date": "9999-12-31"},
    {"expiration_date": "20260101"},
])
def test_produit_invalide_refuse(bad):
    user_id, _, client = new_account()
    form = {"name": "Lait", "quantity": 1, "expiration_date": "", "category": "", "notes": ""}
    assert client.post("/fridge", data={**form, **bad}).status_code == 400
    assert count(FridgeItemDB, user_id) == 0
    assert client.post("/fridge", data={**form, "expiration_date": "2026-12-31"}).status_code == 200
    assert count(FridgeItemDB, user_id) == 1


@pytest.mark.parametrize("start", ["0001-01-01", "9999-12-31", "abc", "2000-01-01", "2100-12-31"])
def test_dates_extremes_du_planning(start):
    _, _, client = new_account()
    assert client.get("/planner", params={"start": start}).status_code == 200


def test_planning_refuse_une_date_ou_une_recette_invalide():
    user_id, _, client = new_account()
    form = {"plan_date": "2026-01-05", "meal_type": "lunch", "recipe_value": "12|Plat"}
    for bad in ({"plan_date": "9999-12-31"}, {"recipe_value": "x|Plat"}, {"recipe_value": "12|" + "p" * 201}):
        assert client.post("/planner/save", data={**form, **bad}).status_code == 303
    assert count(MealPlanDB, user_id) == 0


@pytest.mark.parametrize("big", [2 ** 31, 10 ** 30, 0, -1])
def test_ids_hors_limites(big):
    _, _, admin = new_account(admin=True)
    assert admin.get(f"/admin/users/{big}").status_code == 422
    assert admin.get(f"/planner/prepare/{big}").status_code == 422
    for path in (f"/admin/users/{big}/update", f"/admin/users/{big}/password",
                 f"/admin/users/{big}/delete", f"/admin/fridge/{big}/delete"):
        assert admin.post(path).status_code == 422, path
    for path, field in (("/fridge/delete", "item_id"), ("/recipes/leftover/consume", "leftover_id"),
                        ("/notifications/read", "notification_id"), ("/planner/consume", "plan_id")):
        assert admin.post(path, data={field: big, "consumed_percent": 50}).status_code == 422, path


@pytest.mark.parametrize("field", ["age", "weight", "height"])
def test_admin_valeur_non_numerique(field):
    user_id, email, _ = new_account()
    _, _, admin = new_account(admin=True)
    response = admin.post(f"/admin/users/{user_id}/update", data={"email": email, field: "abc"})
    assert response.headers["location"].endswith("?error=profile")
    assert "profil" in admin.get(response.headers["location"]).text.lower()


# ─── F5 : règles côté admin ─────────────────────────────────────────────────

def reset_password(admin, user_id, password):
    return admin.post(f"/admin/users/{user_id}/password",
                      data={"password": password, "password_confirm": password}).headers["location"]


def test_mots_de_passe_definis_par_un_admin():
    user_id, _, _ = new_account()
    other_admin_id, _, _ = new_account(admin=True)
    _, _, admin = new_account(admin=True)
    for weak in ("abc123", "seulementdeslettres", "12345678", "a1" * 65):
        assert reset_password(admin, user_id, weak).endswith("?error=password")
    assert reset_password(admin, user_id, "Frigo2026") == "/admin"
    # Un compte administrateur demande 12 caractères.
    assert reset_password(admin, other_admin_id, "Frigo2026").endswith("?error=password")
    assert reset_password(admin, other_admin_id, "FrigoAdmin2026") == "/admin"


def test_email_invalide_refuse_par_l_admin():
    user_id, email, client = new_account()
    _, _, admin = new_account(admin=True)
    response = admin.post(f"/admin/users/{user_id}/update", data={"email": "<b>x</b>"})
    assert response.headers["location"].endswith("?error=email")
    assert client.get("/auth/me").json()["email"] == email


@pytest.mark.parametrize("email, password", [
    ("admin@example.test", "Frigo2026"), ("admin@example.test", "seulementdeslettres"), ("pas-un-email", "FrigoAdmin2026"),
])
def test_create_admin_applique_les_memes_regles(monkeypatch, email, password):
    create_admin = importlib.import_module("create_admin")
    monkeypatch.setattr("sys.argv", ["create_admin.py", email])
    monkeypatch.setattr("getpass.getpass", lambda *_: password)
    with pytest.raises(SystemExit):
        create_admin.main()
    with SessionLocal() as db:
        assert db.query(UserDB).filter(UserDB.email == email).count() == 0


# ─── F6 : inscription ───────────────────────────────────────────────────────

def test_inscriptions_limitees_par_adresse(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")

    def register(ip):
        email = f"durci-{uuid.uuid4().hex[:8]}@example.test"
        return new_client().post("/auth/register", json={"email": email, "password": PASSWORD},
                                 headers={"X-Forwarded-For": ip})

    monkeypatch.setattr(rate_limit, "MAX_REGISTRATIONS", 3)
    assert [register("203.0.113.7").status_code for _ in range(4)] == [200, 200, 200, 429]
    assert "Retry-After" in register("203.0.113.7").headers
    assert register("198.51.100.7").status_code == 200


# ─── F7 : navigateur ────────────────────────────────────────────────────────

def assert_secure_headers(response):
    csp = response.headers["content-security-policy"]
    script_src = next(d for d in csp.split("; ") if d.startswith("script-src"))
    assert script_src == "script-src 'self'"
    assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


def test_pages_sans_script_integre_ni_cdn():
    user_id, _, admin = new_account(admin=True)
    for client in (admin, new_client()):
        for path in PAGES + ("/login", "/admin", f"/admin/users/{user_id}", "/inconnue"):
            response = client.get(path)
            assert_secure_headers(response)
            html = response.text
            assert not re.search(r"<script(?![^>]*\bsrc=\"/static/)", html), path
            assert not re.search(r"<[^>]+\son[a-z]+\s*=", html), path
            assert "cdn." not in html, path


def test_en_tetes_presents_sur_les_redirections_et_l_api():
    assert_secure_headers(new_client().get("/planner"))
    assert_secure_headers(new_client().get("/auth/me"))


def test_en_tetes_presents_sur_une_erreur_500(monkeypatch):
    from app.web.pages import profile

    def broken(*_, **__):
        raise RuntimeError("panne simulée")

    _, _, client = new_account()
    monkeypatch.setattr(profile, "_render_profile_body", broken)
    response = client.get("/profile")
    assert response.status_code == 500 and "panne simulée" not in response.text
    assert_secure_headers(response)


def test_fichiers_statiques():
    client = new_client()
    for name in ("theme.js", "app.js", "styles.css", "tailwind.css"):
        response = client.get(f"/static/{name}")
        assert response.status_code == 200, name
        assert "no-store" not in response.headers.get("cache-control", "")
    css = (ROOT / "static" / "tailwind.css").read_text(encoding="utf-8")
    for css_class in (r".dark\:bg-slate-800", r".md\:grid-cols-2", ".bg-pink-500", r".hover\:bg-green-800"):
        assert css_class in css, css_class


def test_les_feuilles_de_style_externes_sont_autorisees():
    csp = new_client().get("/login").headers["content-security-policy"]
    css = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
    hosts = set(re.findall(r"@import[^;]*?(https://[^/'\")]+)", css))
    style_src = next(d for d in csp.split("; ") if d.startswith("style-src"))
    assert hosts and all(host in style_src for host in hosts)
    assert "font-src 'self' https://fonts.gstatic.com" in csp


def test_cors_ferme_par_defaut():
    response = new_client().get("/login", headers={"Origin": "https://site-inconnu.test"})
    assert "access-control-allow-origin" not in response.headers


# ─── F8 : journal admin ─────────────────────────────────────────────────────

def test_journal_pagine_et_separe():
    user_id, _, admin = new_account(admin=True)
    mark = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        db.add(AdminLogDB(admin_user_id=user_id, action="Utilisateur supprimé", details=f"ancien-{mark}", created_at="2026-01-01 00:00:00"))
        db.commit()
        db.add_all([
            AdminLogDB(admin_user_id=user_id, action="Produit ajouté au frigo", details=f"perso-{mark}", created_at="2026-01-02 00:00:00")
            for _ in range(60)
        ])
        db.commit()
    # Soixante actions d'utilisateurs ne masquent plus l'action d'administration.
    page = admin.get("/admin", params={"logs": "admin"}).text
    journal = page.split('data-admin-panel="logs"')[1]
    assert f"ancien-{mark}" in journal and f"perso-{mark}" not in journal
    users = [admin.get("/admin", params={"logs": "users", "page": n}).text.split('data-admin-panel="logs"')[1] for n in (1, 2)]
    assert all(f"perso-{mark}" in p and f"ancien-{mark}" not in p for p in users)
    assert "page=2" in users[0] and "page=1" in users[1]


@pytest.mark.parametrize("params", [{"page": "abc"}, {"page": "-1"}, {"page": "9" * 40}, {"logs": "<script>"}])
def test_journal_parametres_invalides(params):
    _, _, admin = new_account(admin=True)
    response = admin.get("/admin", params=params)
    assert response.status_code == 200 and "<script>\"" not in response.text


# ─── F9 : documentation et hôtes ────────────────────────────────────────────

def test_documentation_fermee_par_defaut():
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert new_client().get(path).status_code == 404, path


def test_l_en_tete_host_n_est_pas_repris():
    response = new_client().get("/admin/", headers={"Host": "pirate.test"})
    assert response.status_code == 400 and "pirate.test" not in str(response.headers)
    assert new_client().get("/admin/").status_code == 404  # pas de redirection automatique


def test_configuration_par_variables(monkeypatch):
    monkeypatch.setenv("ALLOWED_HOSTS", "frigo.test, autre.test")
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://front.test")
    monkeypatch.setenv("ENABLE_DOCS", "1")
    try:
        configured = importlib.reload(main).app
        client = TestClient(configured, base_url="http://frigo.test")
        assert client.get("/login").status_code == 200
        assert client.get("/login", headers={"Host": "pirate.test"}).status_code == 400
        assert client.get("/docs").status_code == 200 and client.get("/openapi.json").status_code == 200
        allowed = client.get("/login", headers={"Origin": "https://front.test"})
        assert allowed.headers["access-control-allow-origin"] == "https://front.test"
        assert "access-control-allow-origin" not in client.get("/login", headers={"Origin": "https://x.test"}).headers
    finally:
        monkeypatch.undo()
        importlib.reload(main)
