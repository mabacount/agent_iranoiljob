"""
SQLite database engine, session helpers, and safe schema migration for Production 1 (v2.1).
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from backend.config import (
    AI_TIMEOUT_SECONDS,
    CONFIDENCE_THRESHOLD,
    DB_PATH,
    DEFAULT_AI_MODEL,
    DEFAULT_LLM_PROVIDER,
    DEFAULT_SANDBOX_MODE,
    DEFAULT_WRITE_DRY_RUN,
    LM_STUDIO_BASE_URL,
    PILOT_MODE,
    SANDBOX_ALLOWED_CV_IDS,
    VAULT_DIR,
)
from backend.database.models import Base, SystemConfig

VAULT_DIR.mkdir(parents=True, exist_ok=True)
DATABASE_URL = f"sqlite:///{DB_PATH}"

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
    echo=False,
)


# Enable WAL Mode for SQLite concurrency & performance on Windows
@event.listens_for(engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA busy_timeout=15000")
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


def _safe_add_columns(conn, table_name: str, columns: list[tuple[str, str]]) -> None:
    """Safely adds missing columns to existing SQLite tables without dropping data."""
    existing_cols = {
        row[1]
        for row in conn.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
    }
    for col_name, col_def in columns:
        if col_name not in existing_cols:
            try:
                conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}"))
                conn.commit()
            except Exception:
                pass


def init_db() -> None:
    """Creates all tables, applies safe SQLite migrations, and seeds non-sensitive defaults."""
    Base.metadata.create_all(bind=engine)

    with engine.connect() as conn:
        _safe_add_columns(
            conn,
            "cv_records",
            [
                ("job_seeker_id", "INTEGER"),
                ("has_personal_cv", "BOOLEAN DEFAULT 0"),
                ("personal_pdf_path", "TEXT"),
                ("oiljob_pdf_path", "TEXT"),
                ("personal_filename", "VARCHAR(255)"),
                ("site_status", "INTEGER DEFAULT 60"),
                ("local_pipeline_status", "VARCHAR(50) DEFAULT 'SYNCED'"),
                ("app_sub_status", "VARCHAR(60) DEFAULT 'queue_pending_ai'"),
                ("occupation_id", "INTEGER"),
                ("occupation_title", "VARCHAR(255)"),
                ("second_occupation_id", "INTEGER"),
                ("second_occupation_title", "VARCHAR(255)"),
                ("second_job_position_type_ref_id", "INTEGER"),
                ("is_oil_tag", "BOOLEAN DEFAULT 0"),
                ("profile_image_url", "TEXT"),
                ("canonical_json", "TEXT"),
                ("raw_site_bundle_json", "TEXT"),
                ("ai_extraction_json", "TEXT"),
                ("rules_report_json", "TEXT"),
                ("photo_moderation_json", "TEXT"),
                ("sanitization_report_json", "TEXT"),
                ("biography_draft_html", "TEXT"),
                ("operator_approved_payload_json", "TEXT"),
                ("operator_approved_at", "DATETIME"),
                ("awaiting_user_since", "DATETIME"),
                ("nudge_days_sent_json", "TEXT DEFAULT '[]'"),
                ("missing_sections_json", "TEXT DEFAULT '[]'"),
                ("last_error_message", "TEXT"),
                ("last_synced_at", "DATETIME"),
            ],
        )
        _safe_add_columns(
            conn,
            "cv_field_mappings",
            [("category", "VARCHAR(100)")],
        )

    # Seed non-sensitive default system configs (NEVER store plaintext API keys here)
    db: Session = SessionLocal()
    try:
        defaults = {
            "sandbox_mode": "true" if DEFAULT_SANDBOX_MODE else "false",
            "allowed_test_cv_ids": json.dumps(SANDBOX_ALLOWED_CV_IDS),
            "write_dry_run": "true" if DEFAULT_WRITE_DRY_RUN else "false",
            "pilot_mode": "true" if PILOT_MODE else "false",
            "llm_provider": DEFAULT_LLM_PROVIDER,
            "ai_endpoint": LM_STUDIO_BASE_URL,
            "ai_model_name": DEFAULT_AI_MODEL,
            "ai_timeout_seconds": str(AI_TIMEOUT_SECONDS),
            "confidence_threshold": str(CONFIDENCE_THRESHOLD),
        }
        for key, val in defaults.items():
            existing = db.query(SystemConfig).filter(SystemConfig.key == key).first()
            if not existing:
                db.add(SystemConfig(key=key, value=val))
        db.commit()
    finally:
        db.close()
