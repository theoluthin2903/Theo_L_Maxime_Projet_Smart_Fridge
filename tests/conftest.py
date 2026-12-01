"""Configuration des tests : base SQLite temporaire et clé JWT de test.
Le fichier .env n'est jamais utilisé (les variables sont définies avant l'import de l'application)."""
import os
import sys
import tempfile
from pathlib import Path

import pytest

_db = Path(tempfile.mkdtemp()) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_db}"
os.environ["JWT_SECRET_KEY"] = "cle-de-test-uniquement-pour-pytest-0123456789"
# Vides plutôt que supprimées : sinon, les valeurs du .env seraient utilisées.
for _name in ("SMTP_HOST", "SMTP_FROM", "APP_BASE_URL", "SMTP_USER", "SMTP_PASSWORD", "SMTP_PORT",
              "SMTP_SECURITY", "ALLOWED_ORIGINS", "ENABLE_DOCS", "TRUST_PROXY", "COOKIE_SECURE"):
    os.environ[_name] = ""
os.environ["ALLOWED_HOSTS"] = "testserver"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from main import app  # noqa: E402
from app.core import shared_limits  # noqa: E402
from app.web import data, nutrition_engine  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_limits():
    shared_limits.clear_all()
    data._RECIPE_CACHE.clear()
    data._FOOD_CACHE.clear()
    nutrition_engine._INGREDIENT_CACHE.clear()
    yield
    shared_limits.clear_all()


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Aucun test n'appelle les vrais services, même si le .env contient une clé."""
    def refuse(*args, **kwargs):
        raise data.requests.ConnectionError("réseau désactivé pendant les tests")

    monkeypatch.setattr(data.requests, "get", refuse)
    for module in (data, nutrition_engine):
        monkeypatch.setattr(module, "USDA_API_KEY", None)


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c
