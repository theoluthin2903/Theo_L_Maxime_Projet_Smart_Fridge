from html import escape
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse

from app.core.session import current_user_id, must_change_password
from app.db.database import SessionLocal
from app.db.models import UserDB


def require_auth(request: Request) -> RedirectResponse | None:
    if request.method.upper() in {"GET", "HEAD", "OPTIONS"}:
        return None

    if current_user_id(request) is None:
        return RedirectResponse(url="/login", status_code=302)

    return None


def check_request(request: Request) -> RedirectResponse | None:
    redirect = require_auth(request)
    if redirect:
        return redirect
    # Mot de passe trop faible : seule la page pour le changer reste accessible.
    if request.url.path != "/password" and must_change_password(request):
        return RedirectResponse(url="/password", status_code=303)
    return None


def register_auth_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        # /logout reste accessible avec un jeton révoqué, pour pouvoir effacer le cookie.
        public_paths = {
            "/login", "/logout", "/verify-email", "/trust-device", "/profile/me", "/docs", "/openapi.json",
        }
        path = request.url.path

        # /auth/* et /profile/me vérifient eux-mêmes la session (réponses JSON).
        if path.startswith("/static/") or path in public_paths:
            return await call_next(request)

        if path.startswith("/auth/"):
            return await call_next(request)

        # La vérification lit la base : hors de la boucle async pour ne pas la bloquer.
        redirect = await run_in_threadpool(check_request, request)
        if redirect:
            return redirect

        return await call_next(request)


def nav(active: str, is_admin: bool = False, unread_count: int = 0) -> str:
    links = [
        ("/", "Accueil"),
        ("/fridge", "Frigo"),
        ("/recipes", "Recettes"),
        ("/nutrition", "Nutrition"),
        ("/planner", "Planning"),
        ("/alerts", "Alertes"),
        ("/notifications", "Notifications"),
        ("/profile", "Profile"),
    ]
    if is_admin:
        links.append(("/admin", "Administration"))
    html = []
    for path, label in links:
        is_active = path == active
        classes = (
            'block rounded-xl bg-white/20 px-4 py-3 font-semibold text-white'
            if is_active
            else 'block rounded-xl bg-white/10 px-4 py-3 text-white/90 transition hover:bg-white/15'
        )
        badge = f'<span class="nav-notification-badge">{unread_count if unread_count < 100 else "99+"}</span>' if path == '/notifications' and unread_count else ''
        html.append(f'<a href="{path}" class="{classes} nav-link-with-badge"><span>{label}</span>{badge}</a>')
    return "".join(html)


def render_page(title: str, active: str, body: str, request: Request | None = None) -> HTMLResponse:
    # Une seule lecture pour le bandeau utilisateur + le rôle admin, en plus de
    # la vérification de session (faite une fois par requête HTTP).
    if request is not None:
        user_email = None
        is_admin = False
        user_id = current_user_id(request)
        if user_id is not None:
            with SessionLocal() as db:
                user = db.query(UserDB).filter(UserDB.id == user_id).first()
                if user:
                    user_email = user.email
                    is_admin = bool(user.is_admin)
        is_logged_in = bool(user_email)
        unread_count = 0
        if is_logged_in and user_id:
            try:
                from app.web.notifications import unread_notification_count
                unread_count = unread_notification_count(int(user_id))
            except Exception as exc:
                print(f"[Notifications] Compteur indisponible : {exc}")
        welcome_block = f"""
            <div class="mt-6 rounded-xl border border-white/15 bg-white/5 p-3 text-sm text-white/90">
                <div class="text-xs uppercase tracking-[0.14em] text-white/60">Bienvenue</div>
                <div class="mt-1 truncate font-semibold text-white">{escape(user_email) if user_email else 'Utilisateur'}</div>
            </div>
        """ if is_logged_in else ""
    else:
        is_logged_in = False
        is_admin = False
        unread_count = 0
        welcome_block = ""

    logout_button = """
        <form method="post" action="/logout" class="mt-4">
            <button type="submit" class="w-full rounded-xl bg-white/10 px-4 py-3 text-left font-semibold text-white transition hover:bg-white/15">
                Se déconnecter
            </button>
        </form>
    """ if is_logged_in else ""

    login_button = """
    <a href="/login" class="mt-4 block w-full rounded-xl bg-white px-4 py-3 text-center font-bold text-green-800 shadow-sm transition hover:bg-green-50 dark:bg-green-600 dark:text-white dark:hover:bg-green-700">
        Se connecter
    </a>
""" if not is_logged_in else ""
    theme_toggle_button = """
        <button
            type="button"
            id="theme-toggle"
            class="mt-4 flex w-full items-center justify-between rounded-xl bg-white/10 px-4 py-3 font-semibold text-white transition hover:bg-white/15"
        >
            <span>Mode sombre</span>
            <span id="theme-toggle-icon" aria-hidden="true">🌙</span>
        </button>
    """

    visitor_class = "" if is_logged_in else "visitor-mode"

    return HTMLResponse(
        f"""
        <!DOCTYPE html>
        <html lang="fr">
        <head>
            <meta charset="UTF-8" />
            <meta name="viewport" content="width=device-width, initial-scale=1.0" />
            <title>{title}</title>
            <script src="/static/theme.js?v=1"></script>
            <script src="/static/app.js?v=2" defer></script>
            <link rel="stylesheet" href="/static/styles.css?v=11" />
            <style>
                /* Visiteur : les formulaires de modification sont visibles mais inutilisables. */
                .visitor-mode form[method="post"] input,
                .visitor-mode form[method="post"] textarea,
                .visitor-mode form[method="post"] select,
                .visitor-mode form[method="post"] button,
                .visitor-mode form[method="POST"] input,
                .visitor-mode form[method="POST"] textarea,
                .visitor-mode form[method="POST"] select,
                .visitor-mode form[method="POST"] button {{
                    pointer-events: none;
                    opacity: 0.55;
                    cursor: not-allowed;
                }}
            </style>
            <!-- Après styles.css, comme le faisait le CDN. Voir tools/tailwind/tailwind.config.js. -->
            <link rel="stylesheet" href="/static/tailwind.css?v=2" />
        </head>
        <body class="bg-green-50 text-slate-800 antialiased transition-colors duration-200 dark:bg-slate-900 dark:text-slate-100 {visitor_class}">
            <div class="flex min-h-screen flex-col md:flex-row">
                <aside class="w-full bg-gradient-to-b from-green-800 to-green-600 p-6 text-white transition-colors duration-200 dark:from-slate-800 dark:to-slate-950 md:w-64">
                    <div class="mobile-header-row">
                        <div class="mb-8 text-2xl font-black mobile-brand">Smart Fridge</div>
                        <button type="button" id="mobile-menu-toggle" class="mobile-menu-toggle" aria-label="Ouvrir le menu" aria-expanded="false">
                            <span></span><span></span><span></span>
                        </button>
                    </div>
                    <div id="mobile-menu" class="mobile-menu">
                        <nav class="flex flex-col gap-3">
                            {nav(active, is_admin, unread_count)}
                        </nav>
                        {theme_toggle_button}
                        {welcome_block}
                        {login_button}
                        {logout_button}
                    </div>
                </aside>
                <main class="flex-1 p-6 md:p-8">
                    <div class="space-y-6">
                        {body}
                    </div>
                </main>
            </div>
        </body>
        </html>
        """
    )