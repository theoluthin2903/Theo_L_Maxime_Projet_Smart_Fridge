"""Données liées à un compte : suppression complète et protection contre les données
orphelines (les tables n'ont pas de clé étrangère vers users)."""
from sqlalchemy import event, func, select, update
from sqlalchemy.orm import Session

from app.db.database import Base, SessionLocal
from app.db.models import AdminLogDB, UserDB

# Le journal mélange l'activité des utilisateurs et les actions des admins. Ces
# entrées-là sont des données personnelles : elles partent avec le compte.
USER_ACTIVITY_ACTIONS = ("Produit ajouté au frigo", "Passage à la journée suivante")
# Ces entrées contiennent l'email du compte indiqué dans target (« #12 »).
ACCOUNT_ACTIONS = ("Compte créé", "Utilisateur modifié", "Mot de passe réinitialisé", "Utilisateur supprimé")
DELETED_ACCOUNT = "Compte supprimé"


class AccountDeletedError(Exception):
    """Le compte a été supprimé pendant la requête : rien n'est enregistré."""


def lock_account(db: Session, user_id: int) -> None:
    """Verrouille le compte jusqu'à la fin de la transaction, ou échoue s'il n'existe plus.

    Cette modification ne change aucune valeur. Elle fait attendre une suppression en
    cours, sous PostgreSQL comme sous SQLite (qui ignore SELECT … FOR UPDATE). À
    appeler en premier dans une transaction, pour éviter les blocages mutuels."""
    users = UserDB.__table__
    result = db.connection().execute(
        update(users).where(users.c.id == user_id).values(session_key=users.c.session_key)
    )
    if result.rowcount != 1:
        raise AccountDeletedError


def _owner_id(row) -> int | None:
    if isinstance(row, AdminLogDB):
        return row.admin_user_id if row.action in USER_ACTIVITY_ACTIONS else None
    return getattr(row, "user_id", None)


@event.listens_for(SessionLocal, "before_flush")
def _check_owners(session, flush_context, instances):
    """Aucune donnée ne peut être ajoutée pour un compte supprimé, même si la requête
    a commencé avant la suppression."""
    owners = {_owner_id(row) for row in session.new} - {None}
    for user_id in sorted(owners):
        lock_account(session, user_id)


def owned_tables() -> list:
    """Tables qui ont une colonne user_id, y compris celles ajoutées plus tard."""
    return [table for table in Base.metadata.sorted_tables if "user_id" in table.c]


def delete_account(db: Session, user_id: int) -> bool:
    """Supprime un compte et ses données, sans valider la transaction."""
    # Le compte d'abord : les ajouts en cours se terminent avant, les suivants échouent.
    if db.query(UserDB).filter(UserDB.id == user_id).delete(synchronize_session=False) != 1:
        return False
    for table in owned_tables():
        db.execute(table.delete().where(table.c.user_id == user_id))
    db.query(AdminLogDB).filter(
        AdminLogDB.admin_user_id == user_id, AdminLogDB.action.in_(USER_ACTIVITY_ACTIONS)
    ).delete(synchronize_session=False)
    # Les actions d'administration restent au journal, mais sans l'email du compte.
    db.query(AdminLogDB).filter(
        AdminLogDB.target == f"#{user_id}", AdminLogDB.action.in_(ACCOUNT_ACTIONS)
    ).update({AdminLogDB.details: DELETED_ACCOUNT}, synchronize_session=False)
    return True


# ─── Données laissées par d'anciennes suppressions (cleanup_orphans.py) ─────

def _orphan_activity():
    return (
        AdminLogDB.action.in_(USER_ACTIVITY_ACTIONS),
        AdminLogDB.admin_user_id.not_in(select(UserDB.id)),
    )


def _orphan_account_logs(db: Session) -> list[int]:
    existing = {f"#{user_id}" for (user_id,) in db.query(UserDB.id)}
    rows = db.query(AdminLogDB.id, AdminLogDB.target, AdminLogDB.details).filter(
        AdminLogDB.action.in_(ACCOUNT_ACTIONS)
    )
    return [
        log_id for log_id, target, details in rows
        if target and target not in existing and details != DELETED_ACCOUNT
    ]


def count_orphans(db: Session) -> dict[str, int]:
    """Nombre de lignes sans compte, par table. Ne modifie rien."""
    users = select(UserDB.id)
    counts = {
        table.name: db.execute(
            select(func.count()).select_from(table).where(table.c.user_id.not_in(users))
        ).scalar()
        for table in owned_tables()
    }
    counts["admin_logs (activité)"] = db.query(AdminLogDB).filter(*_orphan_activity()).count()
    counts["admin_logs (emails à effacer)"] = len(_orphan_account_logs(db))
    return counts


def delete_orphans(db: Session) -> None:
    """Supprime les lignes sans compte et efface les emails, sans valider la transaction."""
    users = select(UserDB.id)
    for table in owned_tables():
        db.execute(table.delete().where(table.c.user_id.not_in(users)))
    db.query(AdminLogDB).filter(*_orphan_activity()).delete(synchronize_session=False)
    log_ids = _orphan_account_logs(db)
    for start in range(0, len(log_ids), 500):
        db.query(AdminLogDB).filter(AdminLogDB.id.in_(log_ids[start:start + 500])).update(
            {AdminLogDB.details: DELETED_ACCOUNT}, synchronize_session=False
        )
