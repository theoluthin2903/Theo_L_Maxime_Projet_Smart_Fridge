import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.core import mailer
from app.core.account_data import AccountDeletedError
from app.db import models  # noqa: F401
from app.db.database import Base, engine
from app.routers.auth import router as auth_router
from app.routers.profile import router as profile_router
from app.web.pages.admin import router as admin_pages_router
from app.web.data import get_themealdb_recipes, get_usda_foods
from app.web.layout import register_auth_middleware, render_page
from app.web.pages.alerts import router as alerts_pages_router
from app.web.pages.authentification import router as auth_pages_router
from app.web.pages.fridge import router as fridge_pages_router
from app.web.pages.home import router as home_pages_router
from app.web.pages.nutrition import router as nutrition_pages_router
from app.web.pages.profile import router as profile_pages_router
from app.web.pages.password import router as password_pages_router
from app.web.pages.planner import router as planner_pages_router
from app.web.pages.notifications import router as notifications_pages_router

mailer.check_configuration()
Base.metadata.create_all(bind=engine)


def env_list(name: str) -> list[str]:
    return [value.strip() for value in os.getenv(name, "").split(",") if value.strip()]


# Domaines acceptés si ALLOWED_HOSTS est vide : le site en ligne et le poste local.
DEFAULT_HOSTS = ["theol-smartfridgeapp.osc-fr1.scalingo.io", "localhost", "127.0.0.1"]

# La documentation de l'API est fermée par défaut (ENABLE_DOCS=1 pour l'ouvrir).
ENABLE_DOCS = os.getenv("ENABLE_DOCS") == "1"

app = FastAPI(
    title="Smart Fridge & Nutrition Coach",
    docs_url="/docs" if ENABLE_DOCS else None,
    redoc_url=None,
    openapi_url="/openapi.json" if ENABLE_DOCS else None,
    # La redirection automatique (/admin/ -> /admin) reprenait l'en-tête Host reçu.
    redirect_slashes=False,
)

# Aucun autre site n'a besoin de l'API : CORS reste fermé, sauf pour les adresses
# indiquées dans ALLOWED_ORIGINS.
if allowed_origins := env_list("ALLOWED_ORIGINS"):
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.mount("/static", StaticFiles(directory="static"), name="static")
app.include_router(auth_router)
app.include_router(profile_router)
app.include_router(home_pages_router)
app.include_router(auth_pages_router)
app.include_router(fridge_pages_router)
app.include_router(nutrition_pages_router)
app.include_router(planner_pages_router)
app.include_router(notifications_pages_router)
app.include_router(alerts_pages_router)
app.include_router(profile_pages_router)
app.include_router(password_pages_router)
app.include_router(admin_pages_router)
register_auth_middleware(app)


CSP = "; ".join([
    "default-src 'self'",
    # Aucun script intégré ni CDN : un script injecté dans une page n'est pas exécuté.
    "script-src 'self'",
    # Les barres de progression utilisent des attributs style="width:…".
    # La police Inter de styles.css vient de Google Fonts.
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data: https://www.themealdb.com",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])
# Swagger a besoin de son CDN et d'un script intégré : uniquement sur /docs.
DOCS_CSP = (
    CSP.replace("script-src 'self'", "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net")
    .replace("style-src 'self'", "style-src 'self' https://cdn.jsdelivr.net")
    .replace("img-src 'self'", "img-src 'self' https://fastapi.tiangolo.com")
)


def add_security_headers(request: Request, response) -> None:
    path = request.url.path
    headers = response.headers
    headers.setdefault("Content-Security-Policy", DOCS_CSP if ENABLE_DOCS and path == "/docs" else CSP)
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("X-Frame-Options", "DENY")  # pas d'affichage dans une iframe (clickjacking)
    headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if not path.startswith("/static/"):
        # Les pages contiennent des données personnelles : pas de copie en cache.
        headers.setdefault("Cache-Control", "no-store")
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    if request.url.scheme == "https" or forwarded == "https":
        headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """En-têtes de sécurité ajoutés aux réponses (les erreurs 500 ont leur propre appel)."""
    response = await call_next(request)
    add_security_headers(request, response)
    return response


# Ajouté en dernier, donc exécuté en premier.
app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=env_list("ALLOWED_HOSTS") or DEFAULT_HOSTS, www_redirect=False
)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    """Erreur 422 sans la valeur reçue : elle peut contenir un mot de passe, ou un NaN
    impossible à écrire en JSON."""
    detail = [{"type": e["type"], "loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
    return JSONResponse({"detail": detail}, status_code=422)


@app.exception_handler(AccountDeletedError)
async def account_deleted_handler(request: Request, exc: AccountDeletedError):
    """Le compte a été supprimé pendant la requête : rien n'a été enregistré."""
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(404)
async def not_found_handler(request: Request, exc: HTTPException):
    body = """
        <section class="mx-auto flex min-h-[70vh] max-w-2xl items-center justify-center">
            <div class="w-full rounded-3xl border border-green-100 bg-white p-8 text-center shadow-sm dark:border-slate-700 dark:bg-slate-800 md:p-12">
                <div class="text-7xl" aria-hidden="true">🧊</div>
                <p class="mt-5 text-sm font-black uppercase tracking-[0.22em] text-pink-500">Erreur 404</p>
                <h1 class="mt-2 text-3xl font-black text-slate-900 dark:text-white md:text-4xl">Page introuvable</h1>
                <p class="mx-auto mt-4 max-w-lg text-slate-500 dark:text-slate-300">
                    L'adresse demandée n'existe pas ou la page a peut-être été déplacée.
                </p>
                <a href="/" class="mt-7 inline-flex rounded-xl bg-pink-500 px-6 py-3 font-bold text-white shadow-sm transition hover:bg-pink-600">
                    🏠 Retour à l'accueil
                </a>
            </div>
        </section>
    """
    response = render_page("Erreur 404", "", body, request)
    response.status_code = 404
    return response


@app.exception_handler(500)
async def internal_error_handler(request: Request, exc: Exception):
    body = """
        <section class="mx-auto flex min-h-[70vh] max-w-2xl items-center justify-center">
            <div class="w-full rounded-3xl border border-green-100 bg-white p-8 text-center shadow-sm dark:border-slate-700 dark:bg-slate-800 md:p-12">
                <div class="text-7xl" aria-hidden="true">🛠️</div>
                <p class="mt-5 text-sm font-black uppercase tracking-[0.22em] text-pink-500">Erreur 500</p>
                <h1 class="mt-2 text-3xl font-black text-slate-900 dark:text-white md:text-4xl">Une erreur est survenue</h1>
                <p class="mx-auto mt-4 max-w-lg text-slate-500 dark:text-slate-300">
                    Smart Fridge a rencontré un problème inattendu. Réessaie dans quelques instants.
                </p>
                <a href="/" class="mt-7 inline-flex rounded-xl bg-pink-500 px-6 py-3 font-bold text-white shadow-sm transition hover:bg-pink-600">
                    🏠 Retour à l'accueil
                </a>
            </div>
        </section>
    """
    response = render_page("Erreur 500", "", body, request)
    response.status_code = 500
    # Cette réponse est créée en dehors du middleware des en-têtes.
    add_security_headers(request, response)
    return response


def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema

    openapi_schema = FastAPI.openapi(app)

    openapi_schema["components"]["securitySchemes"] = {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
        }
    }

    for path in openapi_schema["paths"]:
        for method in openapi_schema["paths"][path]:
            openapi_schema["paths"][path][method]["security"] = [{"BearerAuth": []}]

    app.openapi_schema = openapi_schema
    return app.openapi_schema


app.openapi = custom_openapi
__all__ = [
    "app",
    "get_usda_foods",
    "get_themealdb_recipes",
]