"""Database engine, session factory, and the FastAPI session dependency."""
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import DATABASE_URL

# check_same_thread is a SQLite-only concern; harmless to pass for others.
connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(DATABASE_URL, connect_args=connect_args, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    """Yield a database session, closing it when the request finishes."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    """Create tables. Imported models must be registered before calling."""
    from . import models  # noqa: F401  (ensures models are imported)

    Base.metadata.create_all(bind=engine)
    _migrate()
    _seed_admin()


def _migrate():
    """Lightweight dev migration: add any columns missing on existing tables.

    create_all() never alters an existing table, so when new columns are added
    to a model we ADD COLUMN them here. Idempotent.
    """
    insp = inspect(engine)
    additions = {
        "resumes": {
            "target_company": "TEXT DEFAULT ''",
            "target_salary": "TEXT DEFAULT ''",
            "gen_seconds": "REAL DEFAULT 0",
            "input_tokens": "INTEGER DEFAULT 0",
            "output_tokens": "INTEGER DEFAULT 0",
            "cost": "REAL DEFAULT 0",
            "extra_instructions": "TEXT DEFAULT ''",
            "ats_score": "REAL DEFAULT 0",
            "model": "VARCHAR(64) DEFAULT ''",
            "profile_id": "INTEGER",
            "cover_letter": "TEXT DEFAULT ''",
            "one_page": "BOOLEAN DEFAULT FALSE",
            "one_page_scale": "REAL DEFAULT 1.0",
        },
        "users": {
            "is_admin": "INTEGER DEFAULT 0",
            "is_allowed": "INTEGER DEFAULT 0",
            "template_count": "INTEGER DEFAULT 0",
            "input_tokens": "INTEGER DEFAULT 0",
            "output_tokens": "INTEGER DEFAULT 0",
            "cost": "REAL DEFAULT 0",
            "precheck_enabled": "BOOLEAN DEFAULT TRUE",
            "skills_in_heading": "BOOLEAN DEFAULT FALSE",
            "interview_prompt": "TEXT DEFAULT ''",
            "filename_add_company": "BOOLEAN DEFAULT FALSE",
            "filename_suffix": "VARCHAR(16) DEFAULT ''",
            "extension_enabled": "BOOLEAN DEFAULT FALSE",
            "extension_token": "VARCHAR(64) DEFAULT ''",
        },
        "templates": {
            "input_tokens": "INTEGER DEFAULT 0",
            "output_tokens": "INTEGER DEFAULT 0",
            "cost": "REAL DEFAULT 0",
            "font_theme": "VARCHAR(32) DEFAULT ''",
            "model": "VARCHAR(64) DEFAULT ''",
        },
        "profiles": {
            "model": "VARCHAR(64) DEFAULT ''",
        },
    }
    with engine.begin() as conn:
        for table, columns in additions.items():
            if not insp.has_table(table):
                continue
            existing = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                    # Grandfather accounts that predate the permission system so
                    # they aren't suddenly locked out.
                    if table == "users" and name == "is_allowed":
                        conn.execute(text("UPDATE users SET is_allowed = 1"))

    # Repair: an earlier build added these boolean prefs as INTEGER, which breaks
    # writes on Postgres (bool -> integer column). Coerce them to boolean. SQLite
    # is typeless, so this only matters (and only runs) on Postgres.
    if engine.dialect.name == "postgresql":
        bool_prefs = {"precheck_enabled": "true", "skills_in_heading": "false", "filename_add_company": "false"}
        with engine.begin() as conn:
            cols = {c["name"]: c["type"] for c in inspect(engine).get_columns("users")}
            for name, default in bool_prefs.items():
                col_type = str(cols.get(name, "")).lower()
                if name in cols and "bool" not in col_type:
                    conn.execute(text(f"ALTER TABLE users ALTER COLUMN {name} DROP DEFAULT"))
                    conn.execute(text(
                        f"ALTER TABLE users ALTER COLUMN {name} TYPE boolean "
                        f"USING ({name} <> 0)"
                    ))
                    conn.execute(text(f"ALTER TABLE users ALTER COLUMN {name} SET DEFAULT {default}"))


def _seed_admin():
    """Ensure the configured admin account exists and has admin + usage rights."""
    from .config import ADMIN_EMAIL, ADMIN_PASSWORD
    from .models import User
    from .security import hash_password

    email = ADMIN_EMAIL.strip().lower()
    db = SessionLocal()
    try:
        admin = db.scalar(select(User).where(User.email == email))
        if admin is None:
            admin = User(
                email=email,
                password_hash=hash_password(ADMIN_PASSWORD),
                is_admin=True,
                is_allowed=True,
            )
            db.add(admin)
        else:
            admin.is_admin = True
            admin.is_allowed = True
        db.commit()
    finally:
        db.close()
