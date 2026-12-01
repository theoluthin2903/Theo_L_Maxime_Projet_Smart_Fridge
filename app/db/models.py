import math
from datetime import datetime

from sqlalchemy import Column, Float, Integer, String, Text, TypeDecorator, UniqueConstraint, event

from app.core.security import new_session_key
from app.db.database import Base


class FiniteFloat(TypeDecorator):
    """Nombre décimal sans infini ni NaN.

    Refuse ces valeurs à l'écriture. À la lecture, remplace celles enregistrées avant
    ce contrôle, car elles faisaient planter les pages. Le type en base reste FLOAT."""
    impl = Float
    cache_ok = True

    def __init__(self, fallback=0.0):
        super().__init__()
        self.fallback = fallback

    @property
    def python_type(self):
        return float

    def process_bind_param(self, value, dialect):
        if value is not None and not math.isfinite(value):
            raise ValueError("Nombre infini ou invalide")
        return value

    def process_result_value(self, value, dialect):
        if value is not None and not math.isfinite(value):
            return self.fallback
        return value


class UserDB(Base):
    __tablename__ = "users"
    # SQLite : ne réattribue jamais l'id d'un compte supprimé (bases créées après cet ajout).
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True)
    hashed_password = Column(String)
    age = Column(Integer, nullable=True)
    weight = Column(FiniteFloat(fallback=None), nullable=True)
    height = Column(FiniteFloat(fallback=None), nullable=True)
    sex = Column(String, nullable=True)
    activity = Column(String, nullable=True)
    goal = Column(String, nullable=True)
    is_admin = Column(Integer, nullable=False, default=0)
    # Vide pour les anciens comptes : la clé est alors créée à la prochaine connexion.
    session_key = Column(String, nullable=True, default=new_session_key)
    # Règles respectées par le mot de passe : 0 aucune, 1 utilisateur, 2 administrateur.
    # Vide pour les anciens comptes : calculé à la prochaine connexion.
    password_level = Column(Integer, nullable=True)


class FridgeItemDB(Base):
    __tablename__ = "fridge_items"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    name = Column(String, nullable=False)
    quantity = Column(Integer, default=1)
    expiration_date = Column(String, default="")
    category = Column(String, default="")
    notes = Column(String, default="")


class AppDateDB(Base):
    __tablename__ = "app_dates"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, unique=True, index=True)
    current_date = Column(String, nullable=False)


class DailyLogDB(Base):
    __tablename__ = "daily_logs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    log_date = Column(String, nullable=False, index=True)
    fridge_snapshot = Column(Text, nullable=False, default="[]")
    total_calories = Column(FiniteFloat, default=0)
    total_proteines = Column(FiniteFloat, default=0)
    total_glucides = Column(FiniteFloat, default=0)
    total_lipides = Column(FiniteFloat, default=0)
    created_at = Column(String, nullable=False)


class RecipeTranslationDB(Base):
    __tablename__ = "recipe_translations"
    __table_args__ = (
        UniqueConstraint("meal_id", "target_language", name="uq_recipe_translation_meal_language"),
    )

    id = Column(Integer, primary_key=True, index=True)
    meal_id = Column(String, nullable=False, index=True)
    recipe_name = Column(String, nullable=True)
    source_language = Column(String, nullable=False, default="en")
    target_language = Column(String, nullable=False, default="fr")
    original_text = Column(Text, nullable=False)
    translated_text = Column(Text, nullable=False)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)


class NutritionIntakeDB(Base):
    __tablename__ = "nutrition_intakes"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    meal_id = Column(String, nullable=True, index=True)
    recipe_name = Column(String, nullable=False)
    consumed_percent = Column(FiniteFloat, nullable=False, default=100)
    calories = Column(FiniteFloat, default=0)
    proteines = Column(FiniteFloat, default=0)
    glucides = Column(FiniteFloat, default=0)
    lipides = Column(FiniteFloat, default=0)
    consumed_at = Column(String, nullable=False, index=True)


class RecipeLeftoverDB(Base):
    __tablename__ = "recipe_leftovers"
    __table_args__ = (
        UniqueConstraint("user_id", "meal_id", name="uq_recipe_leftover_user_meal"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    meal_id = Column(String, nullable=False, index=True)
    recipe_name = Column(String, nullable=False)
    remaining_percent = Column(FiniteFloat, nullable=False, default=0)
    calories_remaining = Column(FiniteFloat, default=0)
    proteines_remaining = Column(FiniteFloat, default=0)
    glucides_remaining = Column(FiniteFloat, default=0)
    lipides_remaining = Column(FiniteFloat, default=0)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)


class MealPlanDB(Base):
    __tablename__ = "meal_plans"
    __table_args__ = (UniqueConstraint("user_id", "plan_date", "meal_type", name="uq_meal_plan_slot"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    plan_date = Column(String, nullable=False, index=True)
    meal_type = Column(String, nullable=False)
    meal_id = Column(String, nullable=True)
    recipe_name = Column(String, nullable=False)


class MealPlanConsumptionDB(Base):
    __tablename__ = "meal_plan_consumptions"
    __table_args__ = (UniqueConstraint("user_id", "meal_plan_id", name="uq_meal_plan_consumption"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    meal_plan_id = Column(Integer, nullable=False, index=True)
    consumed_percent = Column(FiniteFloat, nullable=False, default=100)
    consumed_at = Column(String, nullable=False, index=True)


class RecipeNutritionCacheDB(Base):
    __tablename__ = "recipe_nutrition_cache"

    meal_id = Column(String, primary_key=True)
    recipe_name = Column(String, nullable=False)
    calories = Column(FiniteFloat, default=0)
    proteines = Column(FiniteFloat, default=0)
    glucides = Column(FiniteFloat, default=0)
    lipides = Column(FiniteFloat, default=0)
    estimated = Column(Integer, nullable=False, default=0)
    updated_at = Column(String, nullable=False)


class NotificationDB(Base):
    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("user_id", "source_key", name="uq_notification_source"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    level = Column(String, nullable=False, default="info")
    icon = Column(String, nullable=False, default="🔔")
    title = Column(String, nullable=False)
    message = Column(Text, nullable=False, default="")
    source_key = Column(String, nullable=False)
    is_read = Column(Integer, nullable=False, default=0, index=True)
    created_at = Column(String, nullable=False)


class ProcessedRequestDB(Base):
    """Envois de formulaire déjà traités : un double clic ne compte qu'une fois."""
    __tablename__ = "processed_requests"
    __table_args__ = (UniqueConstraint("user_id", "request_key", name="uq_processed_request"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    request_key = Column(String, nullable=False)
    created_at = Column(String, nullable=False)


class RateCounterDB(Base):
    """Compteurs de limites, partagés entre les processus (voir shared_limits.py)."""
    __tablename__ = "rate_counters"

    key = Column(String, primary_key=True)
    used = Column(Integer, nullable=False)
    window_end = Column(FiniteFloat, nullable=False, index=True)


class PendingRegistrationDB(Base):
    """Inscriptions à confirmer par email. Le compte n'existe pas encore : plusieurs
    inscriptions avec le même email n'ont donc aucun effet les unes sur les autres."""
    __tablename__ = "pending_registrations"

    id = Column(Integer, primary_key=True, index=True)
    token_hash = Column(String, nullable=False, unique=True, index=True)
    email = Column(String, nullable=False, index=True)
    hashed_password = Column(String, nullable=False)
    expires_at = Column(FiniteFloat, nullable=False, index=True)


class AdminLogDB(Base):
    __tablename__ = "admin_logs"

    id = Column(Integer, primary_key=True, index=True)
    # ID de l'utilisateur/admin à l'origine de l'action.
    # Les anciens logs peuvent encore contenir 0.
    admin_user_id = Column(Integer, nullable=False, index=True)
    action = Column(String, nullable=False)
    target = Column(String, nullable=True)
    details = Column(String, nullable=True)
    created_at = Column(String, nullable=False)


# Journalise automatiquement toutes les créations de comptes, y compris celles
# réalisées par le formulaire d'inscription normal du projet.
@event.listens_for(UserDB, "after_insert")
def log_user_creation(mapper, connection, target):
    connection.execute(
        AdminLogDB.__table__.insert().values(
            # Pour une inscription classique, le compte créé est lui-même
            # l'acteur de l'événement. Cela évite d'afficher « Système ».
            admin_user_id=target.id,
            action="Compte créé",
            target=f"#{target.id}",
            details=(target.email or "") + (" • administrateur" if target.is_admin else ""),
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
    )