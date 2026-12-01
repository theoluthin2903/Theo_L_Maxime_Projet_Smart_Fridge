import getpass
import sys

from app.core.session import set_password
from app.db.database import Base, engine, SessionLocal
from app.db.models import UserDB
from app.models.auth import MIN_ADMIN_PASSWORD_LENGTH, check_password, normalize_email


def main():
    raw_email = sys.argv[1] if len(sys.argv) > 1 else input("Email administrateur : ")
    try:
        email = normalize_email(raw_email)
        password = check_password(
            getpass.getpass(f"Mot de passe administrateur ({MIN_ADMIN_PASSWORD_LENGTH} caractères minimum) : "),
            admin=True,
        )
    except ValueError as exc:
        print(exc)
        raise SystemExit(1)

    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        user = db.query(UserDB).filter(UserDB.email == email).first()
        if user:
            set_password(user, password)
            user.is_admin = 1
            db.commit()
            print(f"Le compte {email} est maintenant administrateur.")
        else:
            user = UserDB(email=email, is_admin=1)
            set_password(user, password)
            db.add(user)
            db.commit()
            print(f"Compte administrateur créé : {email}")


if __name__ == "__main__":
    main()