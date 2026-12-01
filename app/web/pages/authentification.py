from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.core import mailer
from app.core.session import get_token_from_request, get_user_from_token, revoke_sessions
from app.db.database import SessionLocal
from app.web.layout import render_page

router = APIRouter()

# Affiché seulement si l'envoi d'emails est activé.
DEVICE_LINK_FORM = """
                <p class="mt-6">Connexion bloquée sur un nouvel appareil ? Recevez un lien par email, puis ouvrez-le sur cet appareil.</p>
                <form data-json-form="/auth/device-link" class="auth-form">
                    <div class="field">
                        <label for="device-email">Email</label>
                        <input id="device-email" name="email" type="email" autocomplete="email" required />
                    </div>
                    <button type="submit" class="btn btn-secondary">Recevoir un lien</button>
                    <div class="message message--hidden" role="status"></div>
                </form>
"""


def render_auth_page() -> HTMLResponse:
    return render_page(
        "Authentification | Smart Fridge",
        "/login",
        """
        <section class="auth-shell">
            <div class="auth-card auth-card--green">
                <div class="auth-badge">Smart Fridge</div>
                <h1>Connexion</h1>
                <p>Accédez à votre frigo intelligent et à vos recommandations.</p>

                <form id="login-form" class="auth-form" autocomplete="off">
                    <div class="field field--password">
                        <label for="login-email">Email</label>
                        <input id="login-email" name="email" type="email" placeholder="vous@example.com" autocomplete="off" required />
                    </div>
                    <div class="field field--password">
                        <label for="login-password">Mot de passe</label>
                        <div class="password-input-wrap">
                            <input id="login-password" name="password" type="password" placeholder="••••••••" autocomplete="new-password" required />
                            <button type="button" class="password-toggle" data-target="login-password">Voir</button>
                        </div>
                    </div>
                    <label class="flex cursor-pointer items-center gap-3 text-sm font-semibold text-slate-700 dark:text-slate-200">
                        <input id="remember-me" name="remember_me" type="checkbox" value="true" class="h-4 w-4 rounded border-slate-300 accent-pink-500" />
                        <span>Rester connecté</span>
                    </label>
                    <button type="submit" class="btn btn-primary">Se connecter</button>
                    <div id="login-message" class="message message--hidden"></div>
                </form>
                <!-- device-link -->
            </div>

            <div class="auth-card auth-card--dark">
                <div class="auth-badge auth-badge--light">Nouveau</div>
                <h2>Créer un compte</h2>
                <p>Commencez à organiser votre alimentation et vos achats plus intelligemment.</p>

                <form id="register-form" class="auth-form" autocomplete="off">
                    <div class="field field--password">
                        <label for="register-email">Email</label>
                        <input id="register-email" name="email" type="email" placeholder="nouveau@example.com" autocomplete="off" required />
                    </div>
                    <div class="field field--password">
                        <label for="register-password">Mot de passe</label>
                        <div class="password-input-wrap">
                            <input id="register-password" name="password" type="password" placeholder="8 caractères, une lettre et un chiffre" autocomplete="new-password" required />
                            <button type="button" class="password-toggle" data-target="register-password">Voir</button>
                        </div>
                    </div>
                    <button type="submit" class="btn btn-secondary">S'inscrire</button>
                    <div id="register-message" class="message message--hidden"></div>
                </form>
            </div>
        </section>

        """.replace("<!-- device-link -->", DEVICE_LINK_FORM if mailer.is_enabled() else "")
    )


def render_link_page(title: str, text: str, endpoint: str, button: str, fields: str = "") -> HTMLResponse:
    """Page ouverte depuis un email. Rien n'est validé à l'ouverture, car certaines
    messageries visitent les liens : il faut cliquer sur le bouton."""
    return render_page(f"{title} | Smart Fridge", "/login", f"""
        <section class="auth-shell">
            <div class="auth-card auth-card--green">
                <div class="auth-badge">Smart Fridge</div>
                <h1>{title}</h1>
                <p>{text}</p>
                <form data-json-form="{endpoint}" data-with-token class="auth-form">
                    {fields}
                    <button type="submit" class="btn btn-primary">{button}</button>
                    <div class="message message--hidden" role="status"></div>
                </form>
                <p><a href="/login">Aller à la page de connexion</a></p>
            </div>
        </section>
    """)


@router.get("/verify-email", response_class=HTMLResponse)
def verify_email_page():
    return render_link_page(
        "Confirmer mon inscription",
        "Saisissez le mot de passe choisi à l'inscription. Si vous n'avez pas demandé de compte, fermez cette page.",
        "/auth/verify-email",
        "Créer mon compte",
        """
                    <div class="field">
                        <label for="verify-password">Mot de passe</label>
                        <input id="verify-password" name="password" type="password" autocomplete="current-password" required />
                    </div>""",
    )


@router.get("/trust-device", response_class=HTMLResponse)
def trust_device_page():
    return render_link_page(
        "Utiliser cet appareil",
        "Ne continuez que si vous avez demandé ce lien. Vous devrez ensuite saisir votre mot de passe.",
        "/auth/trust-device",
        "Reconnaître cet appareil",
    )


@router.get("/login", response_class=HTMLResponse)
def login_page():
    return render_auth_page()


@router.post("/logout")
def logout(request: Request):
    # Effacer le cookie ne suffit pas : un jeton copié resterait valable.
    # Cela déconnecte donc le compte sur tous ses appareils.
    with SessionLocal() as db:
        user = get_user_from_token(db, get_token_from_request(request))
        if user:
            revoke_sessions(user)
            db.commit()

    response = RedirectResponse(url="/login", status_code=302)
    response.delete_cookie(key="access_token")
    return response
