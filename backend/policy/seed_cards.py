"""
Seed Policy Card loader & database initializer for Policy RAG (14 core v2.1 cards).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List

from sqlalchemy.orm import Session

from backend.config import POLICY_SEED_PATH
from backend.database.repository import PolicyCardRepo
from backend.schemas.canonical import PolicyCardSchema
from backend.security.system_logger import SystemLogger


def load_seed_policy_cards(seed_path: Path = POLICY_SEED_PATH) -> List[PolicyCardSchema]:
    """Loads and validates the 14 atomic Seed Policy Cards from `vault/policy/seed_policies.json`."""
    path = Path(seed_path)
    if not path.exists():
        raise FileNotFoundError(f"فایل کارت‌های پایه Policy RAG یافت نشد: {path}")

    raw_items = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw_items, list) or len(raw_items) == 0:
        raise ValueError(f"ساختار فایل `{path}` نامعتبر یا خالی است.")

    cards = [PolicyCardSchema(**item) for item in raw_items]
    return cards


def ensure_seed_policies_loaded(db: Session, seed_path: Path = POLICY_SEED_PATH) -> int:
    """
    Idempotently seeds any missing core Policy Cards into SQLite `policy_cards`.
    Never overwrites cards already customized by the operator.
    Returns count of newly inserted seed cards.
    """
    seed_cards = load_seed_policy_cards(seed_path)
    inserted = 0
    for card in seed_cards:
        existing = PolicyCardRepo.get_by_id(db, card.rule_id)
        if existing is None:
            PolicyCardRepo.upsert_card(
                db=db,
                rule_id=card.rule_id,
                scope=card.scope.value,
                title=card.title,
                triggers=card.triggers,
                rule_text=card.rule_text,
                examples=card.examples,
                status=card.status.value,
                updated_by=card.updated_by or "system_seed",
                operation="CREATE",
            )
            inserted += 1

    if inserted > 0:
        SystemLogger.info(
            f"تعداد {inserted} کارت پایه قانون اساسی Policy RAG در دیتابیس بارگذاری شد.",
            module="POLICY_RAG",
        )
    return inserted
