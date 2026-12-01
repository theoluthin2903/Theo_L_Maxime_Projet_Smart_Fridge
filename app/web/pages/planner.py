from datetime import date, datetime, timedelta
from html import escape
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError

from app.core.account_data import lock_account
from app.core.external_limits import ExternalLimitError
from app.core.metabolism import compute_bmr_tdee
from app.core.session import current_user_id
from app.db.database import SessionLocal
from app.db.models import MealPlanConsumptionDB, MealPlanDB, RecipeNutritionCacheDB, UserDB
from app.models.fields import ConsumedPercent, FormId, PathId, parse_app_date
from app.models.profile import is_complete_profile
from app.web.data import (
    get_current_app_date, get_fridge_search_terms, get_recipe_instructions_fr, get_themealdb_recipes,
    is_valid_meal_id, load_fridge_items, record_meal, save_recipe_nutrition,
)
from app.web.layout import render_page
from app.web.nutrition_engine import compute_nutrition_for_recipes_async

router = APIRouter()
MEALS = [("breakfast", "🌅 Petit-déjeuner"), ("lunch", "☀️ Déjeuner"), ("dinner", "🌙 Dîner")]
MAX_RECIPE_NAME_LENGTH = 200
WEEKDAYS = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]


def _parse_start(value: str | None, fallback: date) -> date:
    chosen = parse_app_date(value) or fallback
    return chosen - timedelta(days=chosen.weekday())


def _status(percent: float) -> tuple[str, str]:
    if percent >= 100:
        return "danger", "🔴 Objectif dépassé"
    if percent >= 80:
        return "warning", "🟠 Proche de l’objectif"
    return "good", "🟢 Dans l’objectif"


def _load_week(uid: int, start: str | None):
    """Lit tout ce qu'il faut pour afficher une semaine, sans appel externe."""
    today = get_current_app_date(uid)
    week_start = _parse_start(start, today)
    days = [week_start + timedelta(days=i) for i in range(7)]
    with SessionLocal() as db:
        rows = db.query(MealPlanDB).filter(
            MealPlanDB.user_id == uid,
            MealPlanDB.plan_date >= week_start.isoformat(),
            MealPlanDB.plan_date <= days[-1].isoformat(),
        ).all()
        consumption_rows = db.query(MealPlanConsumptionDB).filter(
            MealPlanConsumptionDB.user_id == uid,
            MealPlanConsumptionDB.meal_plan_id.in_([r.id for r in rows]),
        ).all() if rows else []
        profile = db.query(UserDB).filter(UserDB.id == uid).first()
        targets = None
        if is_complete_profile(profile):
            targets = compute_bmr_tdee(profile)
    return today, days, rows, consumption_rows, targets, get_fridge_search_terms(load_fridge_items(uid))


def _load_nutrition(meal_ids: set[str]) -> dict:
    if not meal_ids:
        return {}
    with SessionLocal() as db:
        cached_rows = db.query(RecipeNutritionCacheDB).filter(RecipeNutritionCacheDB.meal_id.in_(meal_ids)).all()
        return {r.meal_id: r for r in cached_rows}


@router.get("/planner", response_class=HTMLResponse)
async def planner_page(request: Request, start: str | None = None):
    # Les lectures en base et les appels bloquants passent par un thread, pour ne
    # pas figer les autres requêtes pendant ce temps.
    uid = await run_in_threadpool(current_user_id, request)
    if uid is None:
        return RedirectResponse("/login", status_code=302)

    today, days, rows, consumption_rows, targets, terms = await run_in_threadpool(_load_week, uid, start)
    week_start, week_end = days[0], days[-1]
    planned = {(r.plan_date, r.meal_type): r for r in rows}
    consumed_by_plan = {r.meal_plan_id: r for r in consumption_rows}

    suggestions = []
    no_suggestion = "Ajoutez des produits au frigo pour obtenir des recettes à planifier."
    if terms:
        try:
            suggestions = await run_in_threadpool(get_themealdb_recipes, terms, limit=12, user_id=uid)
        except ExternalLimitError:
            no_suggestion = "Trop de recherches de recettes en ce moment. Réessayez un peu plus tard."

    # Les valeurs USDA viennent d'un cache en mémoire quand c'est possible. Le total
    # est aussi gardé en base, pour les repas déjà planifiés.
    if suggestions:
        try:
            nutrition_results = await compute_nutrition_for_recipes_async(
                [r.get("raw_meal") or {} for r in suggestions], user_id=uid
            )
        except Exception as exc:
            print(f"[Planning] Nutrition indisponible : {exc}")
            nutrition_results = [None] * len(suggestions)
        await run_in_threadpool(save_recipe_nutrition, suggestions, nutrition_results)

    meal_ids = {str(r.meal_id) for r in rows if r.meal_id}
    meal_ids.update(str(r.get("meal_id")) for r in suggestions if r.get("meal_id"))
    nutrition_by_id = await run_in_threadpool(_load_nutrition, meal_ids)

    options = "".join(
        f'<option value="{escape(str(r.get("meal_id") or ""), quote=True)}|{escape(r.get("name") or "", quote=True)}">{escape(r.get("name") or "Recette")}</option>'
        for r in suggestions
    )

    target_cal = float(targets["target_calories"]) if targets else 0
    target_p = float(targets["macros"]["proteins_g"]) if targets else 0
    target_g = float(targets["macros"]["carbs_g"]) if targets else 0
    target_l = float(targets["macros"]["fats_g"]) if targets else 0

    day_cards = ""
    week_totals = {"calories": 0.0, "proteines": 0.0, "glucides": 0.0, "lipides": 0.0}
    warning_days = 0
    danger_days = 0

    for day in days:
        slots = ""
        totals = {"calories": 0.0, "proteines": 0.0, "glucides": 0.0, "lipides": 0.0}
        for meal_type, meal_label in MEALS:
            row = planned.get((day.isoformat(), meal_type))
            current = escape(row.recipe_name) if row else "Aucun repas prévu"
            n = nutrition_by_id.get(str(row.meal_id)) if row and row.meal_id else None
            nutrition_html = ""
            if n:
                totals["calories"] += float(n.calories or 0)
                totals["proteines"] += float(n.proteines or 0)
                totals["glucides"] += float(n.glucides or 0)
                totals["lipides"] += float(n.lipides or 0)
                nutrition_html = f'''<div class="meal-plan-slot-nutrition">
                    <span>🔥 {round(n.calories or 0)} kcal</span><span>P {round(n.proteines or 0)} g</span>
                    <span>G {round(n.glucides or 0)} g</span><span>L {round(n.lipides or 0)} g</span>
                </div>'''
            remove = f'''<form method="post" action="/planner/delete" class="inline">
                <input type="hidden" name="plan_date" value="{day.isoformat()}"><input type="hidden" name="meal_type" value="{meal_type}">
                <button class="meal-plan-remove" title="Retirer ce repas">✕</button></form>''' if row and row.id not in consumed_by_plan else ""
            consumption = consumed_by_plan.get(row.id) if row else None
            if row and consumption:
                action_html = f'''<div class="meal-plan-consumed">✅ Mangé à {round(consumption.consumed_percent)} %</div>'''
            elif row and n:
                action_html = f'''<a class="meal-plan-prepare" href="/planner/prepare/{row.id}">👨‍🍳 Préparer</a>'''
            elif row:
                action_html = '<div class="meal-plan-no-nutrition">Nutrition indisponible pour préparer ce repas.</div>'
            else:
                action_html = ""
            # Un repas déjà mangé ne peut plus être modifié.
            edit_form = "" if consumption else f'''<form method="post" action="/planner/save" class="meal-plan-form">
                    <input type="hidden" name="plan_date" value="{day.isoformat()}"><input type="hidden" name="meal_type" value="{meal_type}">
                    <select name="recipe_value" required><option value="">Choisir une recette…</option>{options}</select>
                    <button type="submit">{'Modifier' if row else 'Planifier'}</button>
                </form>'''
            slots += f'''
            <div class="meal-plan-slot {'meal-plan-slot--filled' if row else ''}">
                <div class="meal-plan-slot__head"><strong>{meal_label}</strong>{remove}</div>
                <p class="meal-plan-current">{current}</p>{nutrition_html}{action_html}
                {edit_form}
            </div>'''

        for key in week_totals:
            week_totals[key] += totals[key]
        pct = (totals["calories"] / target_cal * 100) if target_cal else 0
        state, state_label = _status(pct)
        if state == "danger": danger_days += 1
        elif state == "warning": warning_days += 1
        marker = '<span class="meal-plan-today">Aujourd’hui</span>' if day == today else ""
        summary = ""
        if targets:
            summary = f'''<div class="meal-plan-day-summary meal-plan-day-summary--{state}">
                <div class="meal-plan-day-summary__top"><strong>Prévision du jour</strong><span>{round(pct)}%</span></div>
                <div class="meal-plan-day-summary__bar"><i style="width:{min(pct,100):.1f}%"></i></div>
                <strong class="meal-plan-day-summary__cal">🔥 {round(totals['calories'])} / {round(target_cal)} kcal</strong>
                <div class="meal-plan-day-summary__macros"><span>P {round(totals['proteines'])}/{round(target_p)} g</span><span>G {round(totals['glucides'])}/{round(target_g)} g</span><span>L {round(totals['lipides'])}/{round(target_l)} g</span></div>
                <small>{state_label}</small>
            </div>'''
        day_cards += f'''<article class="meal-plan-day meal-plan-day--{state}">
            <header><div><span class="meal-plan-weekday">{WEEKDAYS[day.weekday()]}</span><span class="meal-plan-date">{day.strftime('%d/%m')}</span></div>{marker}</header>
            {summary}<div class="meal-plan-slots">{slots}</div>
        </article>'''

    prev_start = (week_start - timedelta(days=7)).isoformat()
    next_start = (week_start + timedelta(days=7)).isoformat()
    weekly_summary = ""
    if targets:
        avg = {k: v / 7 for k, v in week_totals.items()}
        weekly_summary = f'''<div class="meal-plan-week-summary">
          <div><span>Moyenne prévue / jour</span><strong>🔥 {round(avg['calories'])} kcal</strong></div>
          <div><span>Protéines</span><strong>{round(avg['proteines'])} g</strong></div>
          <div><span>Glucides</span><strong>{round(avg['glucides'])} g</strong></div>
          <div><span>Lipides</span><strong>{round(avg['lipides'])} g</strong></div>
          <div><span>État de la semaine</span><strong>{'🔴 ' + str(danger_days) + ' jour(s) dépassé(s)' if danger_days else ('🟠 ' + str(warning_days) + ' jour(s) proche(s)' if warning_days else '🟢 Planning équilibré')}</strong></div>
        </div>'''

    locked_notice = (
        '<div class="rounded-xl border border-amber-200 bg-amber-50 p-4 text-amber-800">'
        "Ce repas a déjà été mangé : il ne peut plus être modifié ni retiré.</div>"
        if request.query_params.get("locked") == "1" else ""
    )
    body = f'''
    <section class="space-y-6">
      <div class="rounded-2xl border border-green-100 bg-white p-6 shadow-sm dark:border-slate-700 dark:bg-slate-800">
        <div class="flex flex-wrap items-center justify-between gap-4">
          <div><span class="recipe-tag recipe-tag--fridge">🍽️ Organisation</span><h1 class="mt-3 text-3xl font-extrabold">Planificateur de repas</h1>
          <p class="mt-2 text-slate-500 dark:text-slate-300">Planifiez la semaine et voyez vos calories/macros prévues avant même de manger.</p></div>
          <div class="meal-plan-nav"><a href="/planner?start={prev_start}">← Semaine précédente</a><a href="/planner">Aujourd’hui</a><a href="/planner?start={next_start}">Semaine suivante →</a></div>
        </div>
        <div class="mt-5 flex flex-wrap gap-2"><span class="recipe-tag">📅 {week_start.strftime('%d/%m')} → {week_end.strftime('%d/%m/%Y')}</span><span class="recipe-tag recipe-tag--fridge">🍳 {len(suggestions)} recettes proposées depuis le frigo</span></div>
      </div>
      {locked_notice}
      {weekly_summary}
      {'<div class="rounded-xl border border-amber-200 bg-amber-50 p-4 text-amber-800 dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-200">Complétez votre profil (âge, taille, poids, sexe, activité et objectif) pour activer les prévisions nutritionnelles.</div>' if not targets else ''}
      {'<div class="rounded-xl border border-amber-200 bg-amber-50 p-4 text-amber-800 dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-200">' + no_suggestion + '</div>' if not suggestions else ''}
      <div class="meal-plan-grid">{day_cards}</div>
    </section>'''
    return await run_in_threadpool(render_page, "Planificateur", "/planner", body, request)


def _find_slot(db, uid: int, plan_date: str, meal_type: str) -> tuple[MealPlanDB | None, bool]:
    """(repas prévu ou None, déjà mangé). Verrouille d'abord le compte : un repas ne
    peut pas être mangé et modifié en même temps."""
    lock_account(db, uid)
    row = db.query(MealPlanDB).filter(
        MealPlanDB.user_id == uid, MealPlanDB.plan_date == plan_date, MealPlanDB.meal_type == meal_type
    ).first()
    eaten = row is not None and db.query(MealPlanConsumptionDB.id).filter(
        MealPlanConsumptionDB.user_id == uid, MealPlanConsumptionDB.meal_plan_id == row.id
    ).first() is not None
    return row, eaten


@router.post("/planner/save")
def save_meal(request: Request, plan_date: str = Form(...), meal_type: str = Form(...), recipe_value: str = Form(...)):
    user_id = current_user_id(request)
    if user_id is None:
        return RedirectResponse("/login", status_code=302)
    if meal_type not in {x[0] for x in MEALS}:
        return RedirectResponse("/planner", status_code=303)
    if not parse_app_date(plan_date):
        return RedirectResponse("/planner", status_code=303)
    meal_id, sep, recipe_name = recipe_value.partition("|")
    recipe_name = recipe_name.strip()
    if not sep or not is_valid_meal_id(meal_id) or not 1 <= len(recipe_name) <= MAX_RECIPE_NAME_LENGTH:
        return RedirectResponse(f"/planner?start={quote(plan_date)}", status_code=303)
    with SessionLocal() as db:
        row, eaten = _find_slot(db, user_id, plan_date, meal_type)
        if eaten:
            return RedirectResponse(f"/planner?start={quote(plan_date)}&locked=1", status_code=303)
        if row:
            row.meal_id, row.recipe_name = meal_id, recipe_name
        else:
            db.add(MealPlanDB(user_id=int(user_id), plan_date=plan_date, meal_type=meal_type, meal_id=meal_id, recipe_name=recipe_name))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()  # une autre requête vient de remplir ce créneau
    return RedirectResponse(f"/planner?start={quote(plan_date)}", status_code=303)


@router.post("/planner/delete")
def delete_meal(request: Request, plan_date: str = Form(...), meal_type: str = Form(...)):
    user_id = current_user_id(request)
    if user_id is None:
        return RedirectResponse("/login", status_code=302)
    with SessionLocal() as db:
        row, eaten = _find_slot(db, user_id, plan_date, meal_type)
        if eaten:
            # Le recréer ensuite permettrait de le compter deux fois.
            return RedirectResponse(f"/planner?start={quote(plan_date)}&locked=1", status_code=303)
        if row:
            db.delete(row)
            db.commit()
    return RedirectResponse(f"/planner?start={quote(plan_date)}", status_code=303)

@router.get("/planner/prepare/{plan_id}", response_class=HTMLResponse)
def prepare_planned_meal(plan_id: PathId, request: Request):
    user_id = current_user_id(request)
    if user_id is None:
        return RedirectResponse("/login", status_code=302)
    uid = int(user_id)
    with SessionLocal() as db:
        plan = db.query(MealPlanDB).filter(MealPlanDB.id == plan_id, MealPlanDB.user_id == uid).first()
        if not plan:
            return RedirectResponse("/planner", status_code=303)
        consumed = db.query(MealPlanConsumptionDB).filter(MealPlanConsumptionDB.user_id == uid, MealPlanConsumptionDB.meal_plan_id == plan.id).first()
        nutrition = db.query(RecipeNutritionCacheDB).filter(RecipeNutritionCacheDB.meal_id == str(plan.meal_id)).first() if plan.meal_id else None
    instructions = "Préparation non disponible."
    if plan.meal_id:
        try:
            instructions = get_recipe_instructions_fr(str(plan.meal_id), uid)
        except ExternalLimitError:
            instructions = "Trop de demandes en ce moment. Réessayez un peu plus tard."
    meal_label = dict(MEALS).get(plan.meal_type, plan.meal_type)
    nutrition_html = ""
    if nutrition:
        nutrition_html = f'''<div class="planner-prepare-macros">
          <div><span>🔥 Calories</span><strong>{round(nutrition.calories or 0)} kcal</strong></div><div><span>🥩 Protéines</span><strong>{round(nutrition.proteines or 0)} g</strong></div>
          <div><span>🍚 Glucides</span><strong>{round(nutrition.glucides or 0)} g</strong></div><div><span>🥑 Lipides</span><strong>{round(nutrition.lipides or 0)} g</strong></div></div>'''
    if consumed:
        consume_box = f'<div class="planner-prepare-done">✅ Ce repas a déjà été enregistré comme mangé à {round(consumed.consumed_percent)} %.</div>'
    elif nutrition:
        consume_box = f'''<form method="post" action="/planner/consume" class="planner-prepare-consume"><input type="hidden" name="plan_id" value="{plan.id}">
          <label for="consumed_percent"><strong>🍽️ Combien avez-vous mangé ?</strong></label><select id="consumed_percent" name="consumed_percent" required>
          <option value="25">1/4 de la recette (25 %)</option><option value="50">La moitié (50 %)</option><option value="75">3/4 de la recette (75 %)</option><option value="100" selected>Toute la recette (100 %)</option></select>
          <button type="submit">✅ J’ai mangé ce repas</button><p>La portion sera ajoutée à Nutrition. La partie non mangée sera automatiquement enregistrée comme reste.</p></form>'''
    else:
        consume_box = '<div class="planner-prepare-done">Nutrition indisponible : impossible d’enregistrer la portion pour ce repas.</div>'
    instructions_html = escape(instructions).replace("\n", "<br>")
    body = f'''<section class="planner-prepare-page"><a class="planner-prepare-back" href="/planner?start={quote(plan.plan_date)}">← Retour au planning</a>
      <div class="planner-prepare-hero"><div><span class="planner-prepare-kicker">{escape(meal_label)} • {escape(plan.plan_date)}</span><h1>👨‍🍳 {escape(plan.recipe_name)}</h1><p>Préparez la recette puis indiquez la quantité réellement mangée.</p></div></div>
      {nutrition_html}<article class="planner-prepare-instructions"><h2>🥣 Préparation</h2><div>{instructions_html}</div></article>{consume_box}</section>'''
    return render_page("Préparer le repas", "/planner", body, request)


@router.post("/planner/consume")
def consume_planned_meal(request: Request, plan_id: FormId, consumed_percent: ConsumedPercent):
    uid = current_user_id(request)
    if uid is None:
        return RedirectResponse("/login", status_code=302)

    with SessionLocal() as db:
        lock_account(db, uid)
        plan = db.query(MealPlanDB).filter(MealPlanDB.id == plan_id, MealPlanDB.user_id == uid).first()
        if not plan:
            return RedirectResponse("/planner", status_code=303)
        planner_url = f"/planner?start={quote(plan.plan_date)}"
        already = db.query(MealPlanConsumptionDB).filter(
            MealPlanConsumptionDB.user_id == uid, MealPlanConsumptionDB.meal_plan_id == plan.id
        ).first()
        if already:
            return RedirectResponse(planner_url, status_code=303)
        recipe = db.get(RecipeNutritionCacheDB, str(plan.meal_id)) if plan.meal_id else None
        if not recipe:
            return RedirectResponse(f"/planner/prepare/{plan.id}", status_code=303)

        # La contrainte unique refuse un second enregistrement du même repas, même
        # si deux requêtes arrivent ensemble : rien n'est alors ajouté.
        db.add(MealPlanConsumptionDB(
            user_id=uid, meal_plan_id=plan.id, consumed_percent=consumed_percent,
            consumed_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        ))
        try:
            db.flush()
            record_meal(db, uid, recipe, consumed_percent)
            db.commit()
        except IntegrityError:
            db.rollback()
            return RedirectResponse(planner_url, status_code=303)
    return RedirectResponse(f"{planner_url}&consumed=1", status_code=303)
