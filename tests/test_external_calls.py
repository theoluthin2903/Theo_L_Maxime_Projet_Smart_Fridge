"""Tests des appels externes (TheMealDB, USDA, MyMemory) : `python -m pytest`

Aucun vrai appel n'est envoyé : les services sont remplacés par des simulations."""
import asyncio
import uuid

import pytest
import requests
from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.db.models import (
    AppDateDB, DailyLogDB, FridgeItemDB, MealPlanDB, RecipeNutritionCacheDB, UserDB,
)
from app.web import data, nutrition_engine
from app.web.pages import fridge, planner
from main import app

PASSWORD = "Frigo2026!"


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeServices:
    """Simule les services et garde la liste des appels reçus."""

    def __init__(self):
        self.calls = []
        self.down = False

    def get(self, url, params=None, timeout=None, **_):
        params = params or {}
        self.calls.append((url, params))
        if self.down:
            raise requests.ConnectionError("panne simulée")
        if url.endswith("filter.php"):
            return FakeResponse({"meals": [{"idMeal": "101", "strMeal": "Plat test"}]})
        if url.endswith("lookup.php"):
            return FakeResponse({"meals": [{
                "idMeal": params["i"], "strMeal": "Plat test", "strInstructions": "Mix.",
                "strIngredient1": "Salt", "strMeasure1": "100 g",
            }]})
        if url.endswith("list.php"):
            return FakeResponse({"meals": [{"strIngredient": "Tomato"}]})
        return FakeResponse({"foods": [{
            "description": params.get("query", ""),
            "foodNutrients": [{"nutrientName": "Energy", "unitName": "KCAL", "nutrientId": 1008, "value": 50}],
        }]})

    def count(self, end):
        return sum(url.endswith(end) for url, _ in self.calls)

    def searched(self):
        return [params["i"] for url, params in self.calls if url.endswith("filter.php")]


@pytest.fixture
def services(monkeypatch):
    fake = FakeServices()

    class FakeAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def get(self, url, params=None, timeout=None):
            await asyncio.sleep(0)
            return fake.get(url, params, timeout)

    monkeypatch.setattr(data.requests, "get", fake.get)
    monkeypatch.setattr(nutrition_engine.httpx, "AsyncClient", FakeAsyncClient)
    for module in (data, nutrition_engine):
        monkeypatch.setattr(module, "USDA_API_KEY", "cle-fictive")
    return fake


def new_account():
    email = f"externe-{uuid.uuid4().hex[:8]}@example.test"
    client = TestClient(app, follow_redirects=False)
    client.post("/auth/register", json={"email": email, "password": PASSWORD})
    assert client.post("/auth/login", json={"email": email, "password": PASSWORD}).status_code == 200
    with SessionLocal() as db:
        return db.query(UserDB).filter(UserDB.email == email).one().id, client


def fill_fridge(user_id, *names):
    with SessionLocal() as db:
        db.add_all([FridgeItemDB(user_id=user_id, name=name, quantity=1) for name in names])
        db.commit()


def unique(prefix="produit"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def with_slots(external_limits, name, action):
    """Exécute l'action pendant que toutes les places du service sont prises."""
    slots = [external_limits.slot(name) for _ in range(external_limits.MAX_CONCURRENT[name])]
    for s in slots:
        s.__enter__()
    try:
        return action()
    finally:
        for s in slots:
            s.__exit__(None, None, None)


# ─── Instructions de recette (M4) ───────────────────────────────────────────

def test_instructions_refusees_sans_connexion(services):
    response = TestClient(app).get("/recipes/52772/instructions")
    assert response.status_code == 401
    assert services.calls == []


def test_instructions_refusees_avec_un_jeton_revoque(services):
    _, client = new_account()
    token = client.cookies["access_token"]
    client.post("/logout")
    old = TestClient(app, cookies={"access_token": token})
    assert old.get("/recipes/52772/instructions").status_code == 401
    assert services.calls == []


@pytest.mark.parametrize("meal_id", ["abc", "%20", "-1", "1%202", "1%0A", "%D9%A3", "1" * 30])
def test_instructions_refusent_un_id_invalide(services, meal_id):
    _, client = new_account()
    assert client.get(f"/recipes/{meal_id}/instructions").status_code == 404
    assert services.calls == []


def test_instructions_accessibles_une_fois_connecte(services):
    _, client = new_account()
    response = client.get("/recipes/52772/instructions")
    assert response.status_code == 200 and response.json()["instructions"] == "Mix."
    assert services.count("lookup.php") == 1


def test_planning_n_envoie_pas_un_id_invalide(services):
    user_id, client = new_account()
    with SessionLocal() as db:
        plan = MealPlanDB(user_id=user_id, plan_date="2026-01-02", meal_type="lunch", meal_id="x&i=1", recipe_name="Piège")
        db.add(plan)
        db.commit()
        plan_id = plan.id
    page = client.get(f"/planner/prepare/{plan_id}")
    assert page.status_code == 200 and "Préparation non disponible" in page.text
    assert services.calls == []


# ─── Ingrédients recherchés (M3) ────────────────────────────────────────────

def test_nom_de_produit_trop_long_refuse(services):
    user_id, client = new_account()
    form = {"quantity": 1, "expiration_date": "", "category": "", "notes": ""}
    page = client.post("/fridge", data={"name": "a" * 101, **form})
    assert "100 caractères" in page.text
    client.post("/fridge", data={"name": "b" * 100, **form})
    with SessionLocal() as db:
        names = [x.name for x in db.query(FridgeItemDB).filter(FridgeItemDB.user_id == user_id)]
    assert names == ["b" * 100]


def test_un_produit_ne_declenche_qu_une_recherche(services):
    user_id, client = new_account()
    name = ",".join(unique("t") for _ in range(6)) + ";x"
    fill_fridge(user_id, name)
    assert client.get("/recipes").status_code == 200
    assert services.searched() == [name]


def test_un_produit_ne_declenche_qu_une_recherche_usda(services):
    data.get_usda_foods(f"{unique()},a;b", limit=1)
    assert services.count("foods/search") == 1


def test_ingredients_limites_avec_priorite_a_ceux_qui_expirent():
    items = [{"name": f"Produit {i}", "expiration_date": ""} for i in range(30)]
    items += [{"name": "Urgent", "expiration_date": "2026-01-01"}, {"name": "z" * 101, "expiration_date": "2025-01-01"}]
    terms = data.get_fridge_search_terms(items)
    assert len(terms) == data.MAX_RECIPE_TERMS
    assert "Urgent" in terms and "z" * 101 not in terms
    assert data.get_fridge_search_terms([{"name": "Tomato"}, {"name": " tomato "}]) == ["Tomato"]


def test_recherche_limitee_meme_sans_passer_par_le_frigo(services):
    data.get_themealdb_recipes([unique() for _ in range(60)], limit=12)
    assert services.count("filter.php") == data.MAX_RECIPE_TERMS


# ─── Caches (M3) ────────────────────────────────────────────────────────────

def test_recharger_les_pages_ne_relance_aucun_appel(services):
    user_id, client = new_account()
    fill_fridge(user_id, unique())
    assert "Plat test" in client.get("/recipes").text
    before = len(services.calls)
    assert before > 0
    assert client.get("/recipes").status_code == 200
    assert "Plat test" in client.get("/planner").text
    assert len(services.calls) == before


def test_ingredient_commun_recherche_une_seule_fois(services):
    meal = {"strIngredient1": unique(), "strMeasure1": "100 g"}
    results = asyncio.run(nutrition_engine.compute_nutrition_for_recipes_async([meal] * 12))
    assert [r["calories"] for r in results] == [50] * 12
    assert services.count("foods/search") == 1


def test_une_panne_n_est_gardee_qu_une_minute(services, monkeypatch):
    from app.core import external_limits

    clock = [1000.0]
    monkeypatch.setattr(external_limits, "_now", lambda: clock[0])
    terms = [unique()]
    services.down = True
    assert data.get_themealdb_recipes(terms, limit=12) == []
    services.down = False
    assert data.get_themealdb_recipes(terms, limit=12) == []
    clock[0] += 61
    assert [r["name"] for r in data.get_themealdb_recipes(terms, limit=12)] == ["Plat test"]


def test_le_catalogue_survit_a_une_panne(services, monkeypatch):
    monkeypatch.setattr(data, "_PRODUCT_CACHE", (data.time.monotonic() - 10_000, [{"name": "Ancien", "category": "Autre"}]))
    services.down = True
    assert [p["name"] for p in data.get_available_products()] == ["Ancien"]
    data.get_available_products()
    assert services.count("list.php") == 1


def test_cache_borne_et_expire(monkeypatch):
    from app.core import external_limits

    clock = [0.0]
    monkeypatch.setattr(external_limits, "_now", lambda: clock[0])
    cache = external_limits.TTLCache(max_entries=2)
    for key in "abc":
        cache.set(key, key.upper(), ttl=10)
    assert [cache.get(k, "absent") for k in "abc"] == ["absent", "B", "C"]
    clock[0] = 11
    assert cache.get("c", "absent") == "absent"


# ─── Plafonds et simultanéité (M3) ──────────────────────────────────────────

def test_plafonds_par_utilisateur_et_total(monkeypatch):
    from app.core import external_limits, shared_limits

    clock = [0.0]
    monkeypatch.setattr(shared_limits, "_now", lambda: clock[0])
    monkeypatch.setitem(external_limits.HOURLY_LIMITS, "usda", (3, 2))
    external_limits.spend("usda", 1, count=2)
    with pytest.raises(external_limits.ExternalLimitError):
        external_limits.spend("usda", 1)
    external_limits.spend("usda", 2)  # un refus n'a rien consommé
    with pytest.raises(external_limits.ExternalLimitError):
        external_limits.spend("usda", 3)
    clock[0] = 3601
    external_limits.spend("usda", 1)


def test_les_nouvelles_tentatives_usda_comptent(services, monkeypatch):
    from app.core import external_limits

    monkeypatch.setitem(external_limits.HOURLY_LIMITS, "usda", (100, 2))

    class LimitedClient:
        calls = 0

        async def get(self, *_, **__):
            LimitedClient.calls += 1
            response = FakeResponse({})
            response.status_code = 429
            return response

    with pytest.raises(external_limits.ExternalLimitError):
        asyncio.run(nutrition_engine._usda_search_async(LimitedClient(), unique(), user_id=1))
    assert LimitedClient.calls == 2


def test_recettes_au_dela_du_plafond(services, monkeypatch):
    from app.core import external_limits

    monkeypatch.setitem(external_limits.HOURLY_LIMITS, "mealdb", (100, 0))
    user_id, client = new_account()
    fill_fridge(user_id, unique())
    for path in ("/recipes", "/planner"):
        page = client.get(path)
        assert page.status_code == 200 and "Trop de recherches" in page.text
    response = client.get("/recipes/52999/instructions")
    assert response.status_code == 429 and "Retry-After" in response.headers
    assert services.calls == []
    # Le refus n'est pas gardé en cache pour les autres.
    monkeypatch.setitem(external_limits.HOURLY_LIMITS, "mealdb", (100, 100))
    assert "Plat test" in client.get("/recipes").text


def test_trop_de_recherches_simultanees(services):
    from app.core import external_limits

    user_id, client = new_account()
    fill_fridge(user_id, unique())
    page = with_slots(external_limits, "recipes", lambda: client.get("/recipes"))
    assert page.status_code == 200 and "Trop de recherches" in page.text
    response = with_slots(external_limits, "instructions", lambda: client.get("/recipes/52998/instructions"))
    assert response.status_code == 429
    assert services.calls == []
    # Les places sont bien libérées ensuite.
    assert "Plat test" in client.get("/recipes").text


@pytest.mark.parametrize("module, path", [(fridge, "/recipes"), (planner, "/planner")])
def test_recherches_hors_de_la_boucle_async(services, monkeypatch, module, path):
    in_loop = []

    def fake_search(*_, **__):
        try:
            asyncio.get_running_loop()
            in_loop.append(True)
        except RuntimeError:
            in_loop.append(False)
        return []

    monkeypatch.setattr(module, "get_themealdb_recipes", fake_search)
    user_id, client = new_account()
    fill_fridge(user_id, unique())
    assert client.get(path).status_code == 200
    assert in_loop == [False]


def test_plafond_usda_ne_remplace_pas_les_bonnes_valeurs(services, monkeypatch):
    from app.core import external_limits

    monkeypatch.setitem(external_limits.HOURLY_LIMITS, "usda", (0, 0))
    with SessionLocal() as db:
        db.merge(RecipeNutritionCacheDB(meal_id="101", recipe_name="Plat test", calories=777, updated_at="2026-01-01"))
        db.commit()
    user_id, client = new_account()
    fill_fridge(user_id, unique())
    assert client.get("/planner").status_code == 200
    with SessionLocal() as db:
        assert db.get(RecipeNutritionCacheDB, "101").calories == 777
    # Sans nutrition fiable, on ne propose pas d'enregistrer 0 kcal.
    page = client.get("/recipes").text
    assert "Plat test" in page and 'action="/recipes/consume"' not in page


def test_recette_sans_details_ne_remplace_pas_les_bonnes_valeurs(services, monkeypatch):
    from app.core import external_limits

    # Un seul appel autorisé : la recherche passe, mais pas le détail de la recette.
    monkeypatch.setitem(external_limits.HOURLY_LIMITS, "mealdb", (100, 1))
    with SessionLocal() as db:
        db.merge(RecipeNutritionCacheDB(meal_id="101", recipe_name="Plat test", calories=777, updated_at="2026-01-01"))
        db.commit()
    user_id, client = new_account()
    fill_fridge(user_id, unique())
    assert client.get("/planner").status_code == 200
    assert (services.count("filter.php"), services.count("lookup.php")) == (1, 0)
    with SessionLocal() as db:
        assert db.get(RecipeNutritionCacheDB, "101").calories == 777


# ─── Jour suivant (M3)──────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/recipes", "/planner"])
@pytest.mark.parametrize("problem", ["panne", "sans cle"])
def test_usda_indisponible_ne_remplace_pas_les_bonnes_valeurs(services, monkeypatch, path, problem):
    if problem == "panne":
        async def timeout(*_, **__):
            raise nutrition_engine.UsdaLookupError("délai dépassé", is_timeout=True)
        monkeypatch.setattr(nutrition_engine, "_usda_search_async", timeout)
    else:
        monkeypatch.setattr(nutrition_engine, "USDA_API_KEY", None)
    with SessionLocal() as db:
        db.merge(RecipeNutritionCacheDB(meal_id="101", recipe_name="Plat test", calories=777, updated_at="2026-01-01"))
        db.commit()
    user_id, client = new_account()
    fill_fridge(user_id, unique())
    for _ in range(2):  # la seconde visite lit la panne gardée en cache
        page = client.get(path)
        assert page.status_code == 200 and "Plat test" in page.text
        assert 'action="/recipes/consume"' not in page.text
        with SessionLocal() as db:
            assert db.get(RecipeNutritionCacheDB, "101").calories == 777


def test_ingredient_refuse_par_l_usda_ne_bloque_pas_la_recette(monkeypatch):
    async def search(client, term, **_):
        if term == "Inconnu":
            raise nutrition_engine.UsdaLookupError("Erreur 400", is_permanent=True)
        return {"foods": [{"description": term, "foodNutrients": [
            {"nutrientName": "Energy", "unitName": "KCAL", "nutrientId": 1008, "value": 50}]}]}

    monkeypatch.setattr(nutrition_engine, "_usda_search_async", search)
    meal = {"strIngredient1": "Inconnu", "strMeasure1": "1 g", "strIngredient2": "Salt", "strMeasure2": "100 g"}
    result = asyncio.run(nutrition_engine.compute_nutrition_for_recipes_async([meal]))[0]
    assert (result["calories"], result["missing"], result["limited"]) == (50, ["Inconnu"], False)


def test_jour_suivant_limite_les_recherches(services):
    user_id, client = new_account()
    same = unique()
    fill_fridge(user_id, same, same.upper(), *[unique() for _ in range(70)])
    response = client.post("/fridge/next-day")
    assert response.headers["location"].startswith("/?next_day=1&new_date=")
    assert services.count("foods/search") == data.MAX_NEXT_DAY_LOOKUPS
    queries = [p["query"].lower() for url, p in services.calls if url.endswith("foods/search")]
    assert queries.count(same) == 1


def test_jour_suivant_occupe_ne_change_rien(services):
    from app.core import external_limits

    user_id, client = new_account()
    fill_fridge(user_id, unique())
    response = with_slots(external_limits, "next_day", lambda: client.post("/fridge/next-day"))
    assert response.headers["location"] == "/?busy=1"
    assert "Réessayez" in client.get("/?busy=1").text
    with SessionLocal() as db:
        assert db.query(DailyLogDB).filter(DailyLogDB.user_id == user_id).count() == 0
        before = db.query(AppDateDB).filter(AppDateDB.user_id == user_id).one().current_date
    assert client.post("/fridge/next-day").headers["location"].startswith("/?next_day=1")
    with SessionLocal() as db:
        assert db.query(AppDateDB).filter(AppDateDB.user_id == user_id).one().current_date > before
