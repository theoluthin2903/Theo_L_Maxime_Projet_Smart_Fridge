"""Liste les données laissées par des comptes supprimés avant la correction de M1.

    python cleanup_orphans.py           compte les lignes, sans en supprimer
    python cleanup_orphans.py --apply   les supprime (IRRÉVERSIBLE)

Avant --apply : sauvegardez la base et arrêtez le site. Comme le site, ce script
utilise la base du fichier .env et y ajoute les colonnes manquantes au démarrage.

Limite : dans une ancienne base SQLite, si un nouveau compte a repris l'id d'un
compte supprimé, ses données ne peuvent plus être distinguées des anciennes."""
import sys

from app.core.account_data import count_orphans, delete_orphans
from app.db.database import Base, SessionLocal, engine
from app.db.models import UserDB


def main():
    options = sys.argv[1:]
    if options not in ([], ["--apply"]):
        print(__doc__)
        raise SystemExit(2)

    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        print(f"Base : {engine.dialect.name}, {db.query(UserDB).count()} compte(s)")
        counts = count_orphans(db)
        for name, count in counts.items():
            print(f"- {name} : {count}")
        total = sum(counts.values())
        if not total:
            print("Aucune donnée à nettoyer.")
        elif not options:
            print(f"{total} ligne(s) à nettoyer. Rien n'a été supprimé. Pour les nettoyer : --apply")
        elif db.query(UserDB).count() == 0:
            # Table des comptes vide : sans doute la mauvaise base. Tout serait effacé.
            print("Aucun compte dans cette base : nettoyage refusé par sécurité.")
            raise SystemExit(1)
        else:
            # Une seule transaction : en cas d'erreur, rien n'est supprimé.
            delete_orphans(db)
            db.commit()
            print(f"{total} ligne(s) nettoyée(s).")


if __name__ == "__main__":
    main()
