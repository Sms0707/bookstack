"""Operator tasks: migrations and creating staff accounts.

    python -m bookstack.admin migrate
    python -m bookstack.admin create-staff librarian@vit.ac.in "Head Librarian"
"""
import getpass
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_engine
from .models import Role, User
from .security import hash_password


def migrate() -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    command.upgrade(config, "head")


def create_staff(email: str, name: str, password: str) -> None:
    if not 8 <= len(password.encode()) <= 72:
        raise ValueError("Password must be 8 to 72 bytes")
    with Session(get_engine()) as db:
        if db.scalar(select(User).where(User.email == email.lower())):
            raise ValueError("Email already registered")
        db.add(User(email=email.lower(), name=name, role=Role.STAFF, password_hash=hash_password(password)))
        db.commit()


if __name__ == "__main__":
    if sys.argv[1:] == ["migrate"]:
        migrate()
    elif len(sys.argv) == 4 and sys.argv[1] == "create-staff":
        create_staff(sys.argv[2], sys.argv[3], getpass.getpass("Password: "))
    else:
        sys.exit(__doc__)
