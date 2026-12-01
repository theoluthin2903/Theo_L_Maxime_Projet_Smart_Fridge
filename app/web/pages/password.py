"""Changement de son propre mot de passe. Cette page est imposée quand le mot de passe
ne respecte pas les règles du compte (voir must_change_password)."""
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.core import rate_limit
from app.core.account_data import lock_account
from app.core.security import verify_password
from app.core.session import create_user_token, current_user_id, must_change_password, set_password
from app.db.database import SessionLocal
from app.db.models import UserDB
from app.models.auth import (
    MAX_PASSWORD_LENGTH, MIN_ADMIN_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, check_password,
)
from app.routers.auth import set_auth_cookie
from app.web.layout import render_page

router = APIRouter()

PasswordField = Annotated[str, Form(max_length=1000)]
FIELDS = (
    ("current_password", "Mot de passe actuel", "current-password"),
    ("new_password", "Nouveau mot de passe", "new-password"),
    ("confirmation", "Confirmer le nouveau mot de passe", "new-password"),
)


def _page(request: Request, is_admin: bool, message: str = "", status_code: int = 200) -> HTMLResponse:
    minimum = MIN_ADMIN_PASSWORD_LENGTH if is_admin else MIN_PASSWORD_LENGTH
    notices = ""
    if must_change_password(request):
        notices += (
            '<p class="mb-4 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 font-semibold text-amber-800">'
            "Votre mot de passe ne respecte pas les règles de sécurité. Changez-le pour continuer.</p>"
        )
    if message:
        notices += f'<p class="mb-4 rounded-xl bg-red-100 px-4 py-3 font-semibold text-red-700">{message}</p>'
    fields = "".join(
        f"""
            <div class="flex flex-col gap-2">
                <label for="{name}" class="font-semibold text-slate-700">{label}</label>
                <input id="{name}" name="{name}" type="password" required autocomplete="{autocomplete}"
                    class="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 outline-none focus:border-green-500" />
            </div>"""
        for name, label, autocomplete in FIELDS
    )
    page = render_page("Mot de passe", "/profile", f"""
        <div class="rounded-2xl border border-green-100 bg-white p-6 shadow-sm">
            <h1 class="mb-5 text-3xl font-bold text-slate-800">Changer mon mot de passe</h1>
            {notices}
            <p class="mb-4 text-slate-600">
                {minimum} caractères minimum, dont une lettre et un chiffre. Vos autres appareils seront déconnectés.
            </p>
            <form method="post" action="/password" class="grid gap-4 md:grid-cols-2">
                {fields}
                <div class="md:col-span-2">
                    <button type="submit" class="inline-flex rounded-xl bg-green-700 px-5 py-3 font-semibold text-white transition hover:bg-green-800">Enregistrer</button>
                </div>
            </form>
        </div>
    """, request)
    page.status_code = status_code
    return page


@router.get("/password", response_class=HTMLResponse)
def password_page(request: Request):
    user_id = current_user_id(request)
    if user_id is None:
        return RedirectResponse("/login", status_code=302)
    with SessionLocal() as db:
        user = db.get(UserDB, user_id)
        is_admin = bool(user and user.is_admin)
    return _page(request, is_admin)


@router.post("/password", response_class=HTMLResponse)
def change_password(
    request: Request, current_password: PasswordField, new_password: PasswordField, confirmation: PasswordField
):
    user_id = current_user_id(request)
    if user_id is None:
        return RedirectResponse("/login", status_code=302)

    # Réservé avant la transaction : le compteur utilise sa propre connexion.
    attempt = None
    try:
        attempt = rate_limit.start_password_change(user_id)
    except rate_limit.TooManyAttempts:
        pass

    with SessionLocal() as db:
        lock_account(db, user_id)
        user = db.get(UserDB, user_id)
        is_admin = bool(user.is_admin)
        error, status_code = "", 400
        if attempt is None:
            error, status_code = "Trop de tentatives. Réessayez dans quelques minutes.", 429
        elif len(current_password) > MAX_PASSWORD_LENGTH or not verify_password(current_password, user.hashed_password):
            error = "Le mot de passe actuel est incorrect."
        elif new_password != confirmation:
            error = "La confirmation est différente du nouveau mot de passe."
        elif new_password == current_password:
            error = "Le nouveau mot de passe doit être différent de l'actuel."
        else:
            try:
                check_password(new_password, admin=is_admin)
            except ValueError as exc:
                error = f"{exc}."
        if not error:
            set_password(user, new_password)
            db.commit()
            token = create_user_token(db, user, expires_delta=timedelta(hours=12))

    if error:
        return _page(request, is_admin, error, status_code)
    rate_limit.password_change_succeeded(user_id, attempt)
    response = RedirectResponse("/profile?password=changed", status_code=303)
    set_auth_cookie(request, response, token)
    return response
