import uuid
from datetime import date, datetime, timedelta
from html import escape
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError

from app.core.account_data import lock_account
from app.core.external_limits import ExternalLimitError
from app.core.session import current_user_id
from app.db.database import SessionLocal
from app.db.models import (
    AdminLogDB, NutritionIntakeDB, ProcessedRequestDB, RecipeLeftoverDB, RecipeNutritionCacheDB, UserDB,
)
from app.models.fields import ConsumedPercent, FormId, RequestKey, parse_app_date

from app.web.data import (
    DayAlreadyChangedError,
    MAX_PRODUCT_NAME_LENGTH,
    add_fridge_item,
    delete_fridge_item,
    advance_to_next_day,
    get_available_products,
    get_current_app_date,
    get_fridge_search_terms,
    get_themealdb_recipes,
    get_recipe_instructions_fr,
    is_valid_meal_id,
    load_fridge_items,
    record_meal,
    save_recipe_nutrition,
)
from app.web.nutrition_engine import compute_nutrition_for_recipes_async
from app.web.layout import require_auth, render_page

router = APIRouter()

MAX_QUANTITY = 1000
MAX_CATEGORY_LENGTH = 100
MAX_NOTES_LENGTH = 500
RECIPE_ERRORS = {
    "nutrition": "Les valeurs nutritionnelles de cette recette ne sont pas disponibles. Rien n'a été enregistré.",
    "busy": "Le repas n'a pas pu être enregistré. Réessayez dans un instant.",
}


@router.get("/fridge", response_class=HTMLResponse)
def fridge_page(request: Request):
    user_id = current_user_id(request)
    is_logged_in = user_id is not None
    items = load_fridge_items(user_id) if is_logged_in else []
    app_today = get_current_app_date(user_id) if is_logged_in else date.today()
    def category_emoji(category: str) -> str:
        text = (category or "").lower()
        for keywords, emoji in [
            (("fruit",), "🍎"),
            (("légume", "legume", "vegetable"), "🥕"),
            (("viande", "meat", "poultry", "volaille"), "🥩"),
            (("poisson", "fish", "seafood"), "🐟"),
            (("lait", "dairy", "fromage", "cheese", "oeuf", "œuf", "egg"), "🧀"),
            (("boisson", "drink", "beverage"), "🥤"),
            (("épice", "epice", "spice", "condiment", "sauce"), "🌶️"),
            (("céréale", "cereale", "grain", "pain", "bread", "pâte", "pasta"), "🌾"),
            (("dessert", "sweet", "chocolat", "chocolate", "sucre"), "🍫"),
        ]:
            if any(keyword in text for keyword in keywords):
                return emoji
        return "🍽️"

    def expiration_state(expiration: str):
        if not expiration:
            return "normal", '<span class="recipe-tag">📅 Pas de date</span>'
        try:
            days_left = (date.fromisoformat(expiration) - app_today).days
        except ValueError:
            return "normal", f'<span class="recipe-tag">📅 {escape(expiration)}</span>'
        if days_left < 0:
            return "expired", f'<span class="recipe-tag recipe-tag--danger">🚨 Périmé · {escape(expiration)}</span>'
        if days_left == 0:
            return "danger", '<span class="recipe-tag recipe-tag--danger">🔴 Expire aujourd’hui</span>'
        if days_left == 1:
            return "urgent", '<span class="recipe-tag recipe-tag--warn">🟠 Expire demain</span>'
        if days_left <= 3:
            return "warning", f'<span class="recipe-tag recipe-tag--warn">🟡 Expire dans {days_left} jours</span>'
        return "normal", f'<span class="recipe-tag recipe-tag--fridge">📅 Expire le {escape(expiration)}</span>'

    def fridge_card(item):
        delete_form = (
            "<form method='post' action='/fridge/delete' class='fridge-card__delete'>"
            f"<input type='hidden' name='item_id' value='{item['id']}' />"
            "<button type='submit' class='rounded-lg border border-red-200 bg-red-50 px-2 py-1 text-xs font-semibold text-red-700 hover:bg-red-100'>Supprimer</button>"
            "</form>"
            if is_logged_in
            else ""
        )
        category = item.get("category") or ""
        category_tag = (
            f'<span class="recipe-tag">{escape(category)}</span>' if category else ""
        )
        notes = item.get("notes") or ""
        notes_html = f'<p class="fridge-card__notes">📝 {escape(notes)}</p>' if notes else ""
        expiry_state, expiry_badge = expiration_state(item.get("expiration_date"))
        state_classes = {
            "expired": "fridge-card--expired",
            "danger": "fridge-card--danger",
            "urgent": "fridge-card--urgent",
            "warning": "fridge-card--warning",
            "normal": "",
        }.get(expiry_state, "")
        return f"""
        <article class="recipe-card fridge-card {state_classes}">
            <div class="fridge-card__top">
                <span class="fridge-card__emoji" aria-hidden="true">{category_emoji(category)}</span>
                <span class="fridge-card__qty">× {escape(str(item['quantity']))}</span>
            </div>
            <div class="recipe-card__body">
                <h3 class="recipe-card__title">{escape(item['name'])}</h3>
                <div class="recipe-card__meta">{category_tag}{expiry_badge}</div>
                {notes_html}
                {delete_form}
            </div>
        </article>
        """

    items_html = "".join(fridge_card(item) for item in items)
    if not items_html:
        items_html = "<div class='rounded-xl border border-dashed border-slate-300 bg-slate-50 p-4 text-slate-500'>Votre frigo est vide pour le moment.</div>"

    leftovers_html = ""
    if is_logged_in:
        with SessionLocal() as db:
            leftovers = (
                db.query(RecipeLeftoverDB)
                .filter(RecipeLeftoverDB.user_id == int(user_id), RecipeLeftoverDB.remaining_percent > 0)
                .order_by(RecipeLeftoverDB.updated_at.desc())
                .all()
            )
        if leftovers:
            leftover_cards = "".join(
                f"""
                <article class="recipe-card fridge-card">
                    <div class="fridge-card__top">
                        <span class="fridge-card__emoji" aria-hidden="true">🍲</span>
                        <span class="fridge-card__qty">{round(leftover.remaining_percent)}% restant</span>
                    </div>
                    <div class="recipe-card__body">
                        <h3 class="recipe-card__title">{escape(leftover.recipe_name)}</h3>
                        <div class="recipe-card__meta">
                            <span class="recipe-tag recipe-tag--warn">🥡 Reste de recette</span>
                            <span class="recipe-tag">🔥 {round(leftover.calories_remaining)} kcal</span>
                        </div>
                        <p class="recipe-card__desc">Il reste {round(leftover.remaining_percent)}% de cette recette dans le frigo.</p>
                        <form method="post" action="/recipes/leftover/consume" class="mt-3">
                            <input type="hidden" name="leftover_id" value="{leftover.id}">
                            <button class="rounded-xl bg-green-700 px-4 py-2 text-sm font-semibold text-white hover:bg-green-800" type="submit">🍽️ Manger le reste</button>
                        </form>
                    </div>
                </article>
                """ for leftover in leftovers
            )
            leftovers_html = f"""
            <div class="rounded-2xl border border-amber-200 bg-amber-50 p-6 shadow-sm">
                <h2 class="mb-2 text-2xl font-bold text-slate-800">🥡 Restes de recettes</h2>
                <p class="mb-4 text-sm text-slate-600">Les portions non mangées restent ici jusqu'à ce que vous les consommiez.</p>
                <div class="recipe-grid">{leftover_cards}</div>
            </div>
            """

    visitor_notice = "" if is_logged_in else """
        <div class="mb-5 rounded-xl border border-amber-200 bg-amber-50 p-4">
            <p class="font-semibold text-amber-800">Veuillez vous connecter pour compléter votre frigo</p>
            <p class="mt-1 text-sm text-amber-700">
                En mode visiteur, vous pouvez consulter la page, mais vous devez être connecté pour ajouter ou supprimer des aliments.
            </p>
            <a href="/login" class="mt-3 inline-flex rounded-lg bg-green-700 px-4 py-2 text-sm font-semibold text-white hover:bg-green-800">
                Se connecter
            </a>
        </div>
    """
    form_disabled = "" if is_logged_in else "disabled"
    add_button = "Ajouter au frigo" if is_logged_in else "Ajouter au Frigo"
    product_options = get_available_products(limit=None)

    # Menus déroulants du formulaire
    options_html = "".join(
        f'<option value="{escape(product["name"], quote=True)}" '
        f'data-category="{escape(product["category"], quote=True)}">'
        f'{escape(product["name"])}</option>'
        for product in product_options
    )

    categories = sorted(
        {
            (product.get("category") or "Autre").strip()
            for product in product_options
            if (product.get("category") or "").strip()
        },
        key=str.lower,
    )
    category_options_html = "".join(
        f'<option value="{escape(category, quote=True)}">{escape(category)}</option>'
        for category in categories
    )

    quantity_options_html = "".join(
        f'<option value="{quantity}"{" selected" if quantity == 1 else ""}>{quantity}</option>'
        for quantity in range(1, 21)
    )

    today = app_today
    expiration_options = [("", "Pas de date d’expiration")]
    for offset in range(0, 365):
        expiration_day = today + timedelta(days=offset)
        if offset == 0:
            label = f"Aujourd’hui — {expiration_day.strftime('%d/%m/%Y')}"
        elif offset == 1:
            label = f"Demain — {expiration_day.strftime('%d/%m/%Y')}"
        else:
            label = expiration_day.strftime("%d/%m/%Y")
        expiration_options.append((expiration_day.isoformat(), label))

    expiration_options_html = "".join(
        f'<option value="{value}">{label}</option>'
        for value, label in expiration_options
    )

    note_options = [
        ("", "Aucune note"),
        ("À consommer rapidement", "À consommer rapidement"),
        ("Produit ouvert", "Produit ouvert"),
        ("À congeler", "À congeler"),
        ("Décongelé", "Décongelé"),
        ("Prévu pour une recette", "Prévu pour une recette"),
        ("À partager", "À partager"),
    ]
    note_options_html = "".join(
        f'<option value="{escape(value, quote=True)}">{escape(label)}</option>'
        for value, label in note_options
    )

    body = f"""
        {visitor_notice}
        <div class="rounded-2xl border border-green-100 bg-white p-6 shadow-sm">
            <h1 class="mb-5 text-3xl font-bold text-slate-800">Mon frigo</h1>
            <form method="post" action="/fridge" class="grid gap-4 md:grid-cols-2">
                <div class="flex flex-col gap-2 md:col-span-2">
                    <label for="name" class="font-semibold text-slate-700">Produit</label>
                    <select id="name" name="name" required
                        class="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 outline-none focus:border-green-500"
                        {form_disabled}>
                        <option value="">Choisir un produit</option>
                        {options_html}
                    </select>
                </div>

                <div class="flex flex-col gap-2">
                    <label for="quantity" class="font-semibold text-slate-700">Quantité</label>
                    <select id="quantity" name="quantity" required
                        class="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 outline-none focus:border-green-500"
                        {form_disabled}>
                        {quantity_options_html}
                    </select>
                </div>

                <div class="flex flex-col gap-2">
                    <label for="expiration_date" class="font-semibold text-slate-700">Date d’expiration</label>
                    <select id="expiration_date" name="expiration_date"
                        class="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 outline-none focus:border-green-500"
                        {form_disabled}>
                        {expiration_options_html}
                    </select>
                </div>

                <div class="flex flex-col gap-2">
                    <label for="category" class="font-semibold text-slate-700">Catégorie</label>
                    <select id="category" name="category"
                        class="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 outline-none focus:border-green-500"
                        {form_disabled}>
                        <option value="">Choisir une catégorie</option>
                        {category_options_html}
                    </select>
                </div>

                <div class="flex flex-col gap-2">
                    <label for="notes" class="font-semibold text-slate-700">Note</label>
                    <select id="notes" name="notes"
                        class="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 outline-none focus:border-green-500"
                        {form_disabled}>
                        {note_options_html}
                    </select>
                </div>

                <div class="md:col-span-2">
                    <button type="submit"
                        class="inline-flex rounded-xl bg-green-700 px-5 py-3 font-semibold text-white transition hover:bg-green-800">
                        {add_button}
                    </button>
                </div>
            </form>
        </div>

        {leftovers_html}

        <div class="rounded-2xl border border-green-100 bg-white p-6 shadow-sm">
            <h2 class="mb-4 text-2xl font-bold text-slate-800">Contenu actuel</h2>
            <div class="recipe-grid">{items_html}</div>
        </div>
    """
    return render_page("Mon frigo", "/fridge", body, request)


@router.post("/fridge", response_class=HTMLResponse)
def add_to_fridge(
    request: Request,
    name: str = Form(...),
    quantity: int = Form(...),
    expiration_date: str = Form(""),
    category: str = Form(""),
    notes: str = Form(""),
):
    redirect = require_auth(request)
    if redirect:
        return redirect

    user_id = current_user_id(request)

    form_error = ""
    if not name.strip():
        form_error = "Le nom du produit est obligatoire."
    elif len(name.strip()) > MAX_PRODUCT_NAME_LENGTH:
        form_error = f"Le nom du produit est limité à {MAX_PRODUCT_NAME_LENGTH} caractères."
    elif not 1 <= quantity <= MAX_QUANTITY:
        form_error = f"La quantité doit être comprise entre 1 et {MAX_QUANTITY}."
    elif len(category) > MAX_CATEGORY_LENGTH or len(notes) > MAX_NOTES_LENGTH:
        form_error = "La catégorie ou la note est trop longue."
    elif expiration_date and not parse_app_date(expiration_date):
        form_error = "La date d'expiration est invalide."
    if form_error:
        items = load_fridge_items(user_id)
        items_html = "".join(
            f"<li class='rounded-xl border border-slate-200 bg-slate-50 p-4'><strong class='block text-slate-800'>{escape(str(item['name']))}</strong><div class='mt-1 text-sm text-slate-500'>{escape(str(item['quantity']))}</div></li>" for item in items
        )
        body = f"""
            <div class="rounded-2xl border border-green-100 bg-white p-6 shadow-sm">
                <h1 class="mb-4 text-3xl font-bold text-slate-800">Mon frigo</h1>
                <p class="mb-4 rounded-xl bg-red-100 px-4 py-3 font-semibold text-red-700">{form_error}</p>
                <ul class="space-y-3">{items_html}</ul>
            </div>
        """
        page = render_page("Mon frigo", "/fridge", body, request)
        page.status_code = 400
        return page

    if user_id is not None:
        user_id_int = int(user_id)
        add_fridge_item(name, quantity, user_id_int, expiration_date, category, notes)

        # Log de l'ajout : on garde l'utilisateur réel qui a effectué l'action.
        with SessionLocal() as db:
            user = db.query(UserDB).filter(UserDB.id == user_id_int).first()

            details = f"{name.strip()} • quantité : {quantity}"
            if category.strip():
                details += f" • {category.strip()}"
            if expiration_date.strip():
                details += f" • expiration : {expiration_date.strip()}"
            if notes.strip():
                details += f" • note : {notes.strip()}"

            db.add(AdminLogDB(
                admin_user_id=user_id_int,
                action="Produit ajouté au frigo",
                target=name.strip(),
                details=details,
                created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ))
            db.commit()

    return fridge_page(request)


@router.post("/fridge/delete", response_class=HTMLResponse)
def delete_from_fridge(request: Request, item_id: FormId):
    redirect = require_auth(request)
    if redirect:
        return redirect

    user_id = current_user_id(request)

    if user_id is not None:
        delete_fridge_item(item_id, int(user_id))
    return fridge_page(request)


@router.post("/fridge/next-day")
def next_day(request: Request):
    """Sauvegarde le frigo + la nutrition du jour en cours dans Supabase, puis
    fait réellement avancer l'application au jour suivant : la date simulée
    est incrémentée de 1 (le menu déroulant des dates d'expiration en tiendra
    compte) et seuls les produits désormais périmés sont retirés du frigo."""
    redirect = require_auth(request)
    if redirect:
        return redirect

    user_id = current_user_id(request)
    if user_id is not None:
        user_id_int = int(user_id)
        try:
            result = advance_to_next_day(user_id_int)
        except (ExternalLimitError, DayAlreadyChangedError):
            return RedirectResponse(url="/?busy=1", status_code=303)
        new_date_str = result["new_date"].isoformat()
        expired = result["expired_removed"]

        with SessionLocal() as db:
            db.add(AdminLogDB(
                admin_user_id=user_id_int,
                action="Passage à la journée suivante",
                target=None,
                details=(
                    f"Journée du {result['log_date'].isoformat()} enregistrée. "
                    f"Nouvelle date : {new_date_str}. "
                    f"{expired} produit(s) périmé(s) retiré(s) du frigo."
                ),
                created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ))
            db.commit()

        return RedirectResponse(
            url=f"/?next_day=1&new_date={new_date_str}&expired={expired}",
            status_code=303,
        )

    return RedirectResponse(url="/?next_day=1", status_code=303)


@router.get("/recipes", response_class=HTMLResponse)
async def recipes_page(request: Request):
    # Les GET sont volontairement accessibles aux visiteurs dans ce projet.
    # On contrôle donc explicitement la connexion ici : un visiteur ne doit
    # jamais réutiliser le contenu du frigo global du dernier utilisateur.
    # Les lectures en base et les appels bloquants passent par un thread, pour ne
    # pas figer les autres requêtes pendant ce temps.
    user_id = await run_in_threadpool(current_user_id, request)
    if user_id is None:
        body = """
        <div class="rounded-2xl border border-green-100 bg-white p-6 shadow-sm">
            <h1 class="mb-3 text-3xl font-bold text-slate-800">Recettes</h1>
            <div class="rounded-xl border border-amber-200 bg-amber-50 p-5">
                <p class="font-semibold text-amber-800">Connectez-vous pour voir vos recettes</p>
                <p class="mt-1 text-sm text-amber-700">Les recettes sont proposées à partir des produits présents dans votre frigo.</p>
                <a href="/login" class="mt-3 inline-flex rounded-lg bg-pink-500 px-4 py-2 text-sm font-semibold text-white hover:bg-pink-600">Se connecter</a>
            </div>
        </div>
        """
        return await run_in_threadpool(render_page, "Recettes", "/recipes", body, request)

    # Une seule requête Supabase suffit pour reconstruire le contexte du frigo.
    # Cela rend aussi l'accès direct /recipes fiable après connexion/refresh.
    items = await run_in_threadpool(load_fridge_items, user_id)
    terms = get_fridge_search_terms(items)
    recipe_data = []
    limit_reached = False
    if terms:
        try:
            recipe_data = await run_in_threadpool(get_themealdb_recipes, terms, limit=12, user_id=user_id)
        except ExternalLimitError:
            limit_reached = True

    # Pipeline asynchrone (httpx + asyncio.gather) : calcule les calories et
    # macros réelles de chaque recette en interrogeant l'USDA pour tous ses
    # ingrédients, pour toutes les recettes, en parallèle. Voir
    # app/web/nutrition_engine.py. Si l'USDA est injoignable, on affiche
    # simplement les recettes sans nutrition plutôt que de casser la page.
    if recipe_data:
        try:
            nutrition_results = await compute_nutrition_for_recipes_async(
                [recipe.get("raw_meal") or {} for recipe in recipe_data], user_id=user_id
            )
        except Exception as exc:
            print(f"[Recettes] Calcul nutritionnel indisponible : {exc}")
            nutrition_results = [None] * len(recipe_data)
        await run_in_threadpool(save_recipe_nutrition, recipe_data, nutrition_results)
        for recipe, nutrition in zip(recipe_data, nutrition_results):
            # Total incomplet : on ne l'affiche pas et on ne propose pas de l'enregistrer.
            recipe["nutrition"] = None if nutrition and nutrition["limited"] else nutrition

    def recipe_card(recipe):
        image = (
            f'<img class="recipe-card__img" src="{escape(recipe["image"])}/preview" alt="{escape(recipe["name"])}" loading="lazy">'
            if recipe.get("image")
            else ""
        )
        tags = "".join(
            f'<span class="recipe-tag recipe-tag--fridge">🧊 {escape(name)}</span>'
            for name in recipe.get("matched", [])
        )
        nutrition = recipe.get("nutrition")
        nutrition_html = ""
        if nutrition:
            estimated_note = (
                ' <span class="recipe-tag">≈ estimé</span>' if nutrition.get("estimated") else ""
            )
            nutrition_html = f"""
                <div class="recipe-card__meta">
                    <span class="recipe-tag recipe-tag--fridge">🔥 {nutrition['calories']} kcal</span>
                    <span class="recipe-tag">P {nutrition['proteines']} g</span>
                    <span class="recipe-tag">G {nutrition['glucides']} g</span>
                    <span class="recipe-tag">L {nutrition['lipides']} g</span>
                    {estimated_note}
                </div>
            """
        meal_id = escape(str(recipe.get("meal_id") or ""), quote=True)
        details = (
            f"""<details class="recipe-card__details recipe-preparation" data-meal-id="{meal_id}">
                <summary>🍳 Voir la préparation</summary>
                <div class="recipe-preparation__content mt-3 whitespace-pre-line text-sm leading-6 text-slate-700 dark:text-slate-200">Cliquez pour charger la préparation en français…</div>
            </details>"""
            if meal_id
            else ""
        )
        return f"""
        <article class="recipe-card">
            {image}
            <div class="recipe-card__body">
                <h3 class="recipe-card__title">{escape(recipe['name'])}</h3>
                <div class="recipe-card__meta">
                    <span class="recipe-tag">⏱ {escape(recipe['time'])}</span>
                    <span class="recipe-tag">👍 {escape(recipe['difficulty'])}</span>
                </div>
                <div class="recipe-card__meta">{tags}</div>
                {nutrition_html}
                <p class="recipe-card__desc">{escape(recipe['description'])}</p>
                {f'''
                <form method="post" action="/recipes/consume" class="recipe-consume-form">
                    <p class="recipe-consume-form__title">🍽️ Combien avez-vous mangé ?</p>
                    <div class="recipe-consume-form__controls">
                        <input type="hidden" name="meal_id" value="{meal_id}">
                        <input type="hidden" name="request_key" value="{uuid.uuid4().hex}">
                        <select name="consumed_percent" class="recipe-consume-form__select">
                            <option value="25">1/4 de la recette (25%)</option>
                            <option value="50">La moitié (50%)</option>
                            <option value="75">3/4 de la recette (75%)</option>
                            <option value="100">Toute la recette (100%)</option>
                        </select>
                        <button type="submit" class="recipe-consume-form__button">🍽️ Ajouter à mon suivi</button>
                    </div>
                </form>
                ''' if nutrition else ""}
                {details}
            </div>
        </article>
        """

    # Seuls nos propres messages sont affichés, jamais le texte de l'URL.
    error_text = RECIPE_ERRORS.get(request.query_params.get("error", ""), "")
    error_notice = (
        f'<p class="mb-4 rounded-xl bg-red-100 px-4 py-3 font-semibold text-red-700">{error_text}</p>'
        if error_text else ""
    )
    cards = "".join(recipe_card(recipe) for recipe in recipe_data)
    if limit_reached:
        cards = "<div class='rounded-xl border border-amber-200 bg-amber-50 p-5 text-amber-800'>Trop de recherches de recettes en ce moment. Réessayez un peu plus tard.</div>"
    elif not cards:
        cards = "<div class='rounded-xl border border-dashed border-slate-300 bg-slate-50 p-5 text-slate-500'>Ajoutez un produit au frigo pour obtenir des recettes correspondantes.</div>"
    body = f"""
        <div class="rounded-2xl border border-green-100 bg-white p-6 shadow-sm">
            <h1 class="mb-5 text-3xl font-bold text-slate-800">Recettes</h1>
            {error_notice}
            <div class="recipe-grid">{cards}</div>
        </div>
    """
    return await run_in_threadpool(render_page, "Recettes", "/recipes", body, request)


@router.post("/recipes/consume")
def consume_recipe(
    request: Request,
    meal_id: Annotated[str, Form(max_length=20)],
    consumed_percent: ConsumedPercent,
    request_key: RequestKey,
):
    user_id = current_user_id(request)
    if user_id is None:
        return RedirectResponse(url="/login", status_code=303)

    now = datetime.now()
    with SessionLocal() as db:
        # Le nom et les valeurs viennent du serveur, jamais du formulaire.
        recipe = db.get(RecipeNutritionCacheDB, meal_id) if is_valid_meal_id(meal_id) else None
        if recipe is None:
            return RedirectResponse(url="/recipes?error=nutrition", status_code=303)

        db.add(ProcessedRequestDB(
            user_id=user_id, request_key=request_key, created_at=now.strftime("%Y-%m-%d %H:%M:%S"),
        ))
        try:
            db.flush()
        except IntegrityError:
            # Même formulaire envoyé deux fois : le repas est déjà enregistré.
            db.rollback()
            return RedirectResponse(url="/nutrition?added=1", status_code=303)

        db.query(ProcessedRequestDB).filter(
            ProcessedRequestDB.user_id == user_id,
            ProcessedRequestDB.created_at < (now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S"),
        ).delete(synchronize_session=False)
        try:
            record_meal(db, user_id, recipe, consumed_percent)
            db.commit()
        except IntegrityError:
            db.rollback()
            return RedirectResponse(url="/recipes?error=busy", status_code=303)
    return RedirectResponse(url="/nutrition?added=1", status_code=303)


@router.post("/recipes/leftover/consume")
def consume_recipe_leftover(request: Request, leftover_id: FormId):
    user_id = current_user_id(request)
    if user_id is None:
        return RedirectResponse(url="/login", status_code=303)

    with SessionLocal() as db:
        lock_account(db, user_id)
        query = db.query(RecipeLeftoverDB).filter(
            RecipeLeftoverDB.id == leftover_id, RecipeLeftoverDB.user_id == user_id
        )
        # PostgreSQL verrouille la ligne. SQLite ignore ce verrou : c'est le nombre
        # de lignes supprimées qui garantit qu'un reste n'est mangé qu'une fois.
        leftover = query.with_for_update().first()
        if leftover:
            intake = NutritionIntakeDB(
                user_id=user_id, meal_id=leftover.meal_id, recipe_name=leftover.recipe_name,
                consumed_percent=leftover.remaining_percent, calories=leftover.calories_remaining,
                proteines=leftover.proteines_remaining, glucides=leftover.glucides_remaining,
                lipides=leftover.lipides_remaining,
                consumed_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            )
            if query.delete(synchronize_session=False) == 1:
                db.add(intake)
                db.commit()
    return RedirectResponse(url="/nutrition?added=1", status_code=303)


@router.get("/recipes/{meal_id}/instructions", response_class=JSONResponse)
def recipe_instructions(request: Request, meal_id: str):
    # require_auth laisse passer les GET : la connexion est vérifiée ici, car cette
    # route peut appeler des services externes et écrire en base.
    user_id = current_user_id(request)
    if user_id is None:
        return JSONResponse({"detail": "Authentification requise"}, status_code=401)
    if not is_valid_meal_id(meal_id):
        return JSONResponse({"detail": "Recette introuvable"}, status_code=404)
    try:
        instructions = get_recipe_instructions_fr(meal_id, user_id)
    except ExternalLimitError:
        return JSONResponse(
            {"detail": "Trop de demandes. Réessayez un peu plus tard."},
            status_code=429,
            headers={"Retry-After": "60"},
        )
    return JSONResponse({"instructions": instructions})
