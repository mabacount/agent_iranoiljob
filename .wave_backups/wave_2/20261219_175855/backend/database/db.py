import json
from contextlib import contextmanager
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker, Session
from backend.config import DB_PATH, DEFAULT_SANDBOX_MODE, DEFAULT_WRITE_DRY_RUN, LM_STUDIO_BASE_URL, DEFAULT_AI_MODEL
from backend.database.models import Base, SystemConfig

DATABASE_URL = f"sqlite:///{DB_PATH}"

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
    echo=False
)

# Enable WAL Mode for SQLite concurrency & performance in Windows
@event.listens_for(engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

@contextmanager
def get_db_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def init_db():
    Base.metadata.create_all(bind=engine)

    # Safe SQLite column migrations for existing databases
    with engine.connect() as conn:
        for col, col_type in [
            ("has_personal_cv", "BOOLEAN DEFAULT 0"),
            ("personal_pdf_path", "TEXT"),
            ("oiljob_pdf_path", "TEXT"),
            ("personal_filename", "VARCHAR(255)")
        ]:
            try:
                conn.execute(text(f"ALTER TABLE cv_records ADD COLUMN {col} {col_type}"))
                conn.commit()
            except Exception:
                pass
        try:
            conn.execute(text("ALTER TABLE cv_field_mappings ADD COLUMN category VARCHAR(100)"))
            conn.commit()
        except Exception:
            pass
    
    # Seed default system configs if empty
    db: Session = SessionLocal()
    try:
        defaults = {
            "sandbox_mode": "true" if DEFAULT_SANDBOX_MODE else "false",
            "allowed_test_cv_ids": json.dumps([]),
            "write_dry_run": "true" if DEFAULT_WRITE_DRY_RUN else "false",
            "ai_endpoint": LM_STUDIO_BASE_URL,
            "ai_model_name": DEFAULT_AI_MODEL,
        }
        for key, val in defaults.items():
            existing = db.query(SystemConfig).filter(SystemConfig.key == key).first()
            if not existing:
                db.add(SystemConfig(key=key, value=val))
        db.commit()
    finally:
        db.close()
