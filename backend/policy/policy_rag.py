"""
Dynamic Two-Stage Filtered Policy RAG Engine & Safe Operator CRUD Lifecycle (v2.1).

Architecture:
1. Two-layer atomic Policy Cards:
   - GLOBAL (4 cards: POL-GLB-01..04): ALWAYS included in every resume evaluation.
   - CONDITIONAL (10+ cards: POL-CND-01..10 and future operator-added cards): retrieved selectively.
2. Two-stage retrieval pipeline:
   - Stage 1 (`extract_resume_signals`): lightweight signal extraction from CanonicalResume + PDF metadata.
   - Stage 2 (`retrieve_relevant_policies`): hybrid retrieval combining explicit trigger matching
     and lightweight in-memory TF-IDF cosine similarity (zero heavy external ML downloads),
     returning top 3-5 relevant CONDITIONAL cards alongside all active GLOBAL cards.
3. Safe Operator CRUD Lifecycle:
   - `preview_policy_change`: Conflict Detection + old/new Diff Preview before committing.
   - `commit_policy_change`: atomic save with version increment, `PolicyCardVersion` snapshot,
     and instant TF-IDF re-indexing.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from backend.database.models import PolicyCard
from backend.database.repository import AuditLogRepo, PolicyCardRepo
from backend.policy.seed_cards import ensure_seed_policies_loaded
from backend.schemas.canonical import (
    AttachmentGuardResult,
    CanonicalResume,
    PolicyCardSchema,
    PolicyCardScope,
    PolicyCardStatus,
    PolicyDiffPreview,
)

STOP_WORDS = {
    "در", "به", "از", "با", "برای", "که", "این", "آن", "است", "شود", "های", "را", "و", "یا",
    "بر", "تا", "هر", "نیز", "اما", "اگر", "عدم", "فقط", "the", "and", "for", "with", "of", "to", "in",
}

CONTRADICTION_PAIRS = [
    ({"رد قطعی", "رد شود", "رد شوند", "ممنوع"}, {"تایید شود", "قابل تایید", "پذیرفته", "مجاز"}),
    ({"منحصراً آقا", "فقط آقا"}, {"خانم", "هر دو جنسیت", "بدون محدودیت جنسیتی"}),
    ({"اعطا نمی‌شود", "مشمول نیست"}, {"اعطا شود", "تیک نفتی داده شود"}),
]


def _normalize_text(text: str) -> str:
    if not text:
        return ""
    s = str(text).lower().replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ")
    s = re.sub(r"[^\w\s\u0600-\u06FF]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _tokenize(text: str) -> List[str]:
    norm = _normalize_text(text)
    return [tok for tok in norm.split() if len(tok) >= 2 and tok not in STOP_WORDS]


def _orm_to_schema(card: PolicyCard) -> PolicyCardSchema:
    try:
        triggers = json.loads(card.triggers_json or "[]")
    except Exception:
        triggers = []
    try:
        examples = json.loads(card.examples_json or "[]")
    except Exception:
        examples = []
    return PolicyCardSchema(
        rule_id=card.rule_id,
        scope=PolicyCardScope(card.scope),
        title=card.title or "",
        triggers=triggers if isinstance(triggers, list) else [],
        rule_text=card.rule_text or "",
        examples=examples if isinstance(examples, list) else [],
        status=PolicyCardStatus(card.status),
        version=int(card.version or 1),
        updated_by=card.updated_by or "system",
        updated_at=card.updated_at.isoformat() if card.updated_at else None,
    )


class PolicyRagEngine:
    """In-memory indexed Filtered Policy RAG + Safe CRUD manager."""

    _instance: Optional["PolicyRagEngine"] = None

    def __init__(self) -> None:
        self._cards: List[PolicyCardSchema] = []
        self._idf: Dict[str, float] = {}
        self._doc_vectors: Dict[str, Dict[str, float]] = {}

    @classmethod
    def get_instance(cls) -> "PolicyRagEngine":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ------------------------------------------------------------------
    # Indexing & Initialization
    # ------------------------------------------------------------------
    def initialize(self, db: Session) -> int:
        """Seeds the 14 core cards if missing and builds the hybrid retrieval index."""
        ensure_seed_policies_loaded(db)
        return self.reindex(db)

    def reindex(self, db: Session) -> int:
        """Rebuilds TF-IDF vectors immediately after any policy card CRUD mutation."""
        orm_cards = PolicyCardRepo.list_all(db, include_deprecated=False)
        self._cards = [_orm_to_schema(c) for c in orm_cards]
        self._build_tfidf_index(self._cards)
        return len(self._cards)

    def load_cards_in_memory(self, cards: List[PolicyCardSchema]) -> None:
        """Loads cards directly in memory (useful for unit tests without DB)."""
        self._cards = [c for c in cards if c.status == PolicyCardStatus.ACTIVE]
        self._build_tfidf_index(self._cards)

    def _build_tfidf_index(self, cards: List[PolicyCardSchema]) -> None:
        df: Counter = Counter()
        doc_tfs: Dict[str, Counter] = {}

        for card in cards:
            corpus_text = " ".join(
                [
                    card.title,
                    " ".join(card.triggers),
                    " ".join(card.triggers),  # boost trigger terms
                    card.rule_text,
                    " ".join(card.examples),
                ]
            )
            tokens = _tokenize(corpus_text)
            tf = Counter(tokens)
            doc_tfs[card.rule_id] = tf
            for tok in tf.keys():
                df[tok] += 1

        n_docs = max(len(cards), 1)
        self._idf = {tok: math.log((n_docs + 1) / (count + 1)) + 1.0 for tok, count in df.items()}
        self._doc_vectors = {}

        for rule_id, tf in doc_tfs.items():
            vec = {tok: (cnt * self._idf.get(tok, 1.0)) for tok, cnt in tf.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            self._doc_vectors[rule_id] = {tok: val / norm for tok, val in vec.items()}

    def _cosine_similarity(self, query_tokens: List[str], rule_id: str) -> float:
        doc_vec = self._doc_vectors.get(rule_id)
        if not doc_vec or not query_tokens:
            return 0.0
        q_tf = Counter(query_tokens)
        q_vec = {tok: cnt * self._idf.get(tok, 1.0) for tok, cnt in q_tf.items()}
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
        dot = sum((val / q_norm) * doc_vec.get(tok, 0.0) for tok, val in q_vec.items())
        return float(dot)

    # ------------------------------------------------------------------
    # Stage 1: Lightweight Signal Extraction
    # ------------------------------------------------------------------
    @staticmethod
    def extract_resume_signals(
        canonical: CanonicalResume,
        attachment_guard: Optional[AttachmentGuardResult] = None,
        pdf_text: str = "",
    ) -> Dict[str, Any]:
        """Extracts structured lightweight signals from a resume to drive filtered retrieval."""
        occ = canonical.career.occupation_title or ""
        sec_occ = canonical.career.second_occupation_title or ""
        domain = canonical.career.domain_activity or ""
        edu_titles = [
            f"{e.education_level_label or ''} {e.majorsref_title or ''} {e.description or ''}".strip()
            for e in canonical.educational_records
        ]
        exp_titles = [
            f"{ex.title or ''} {ex.location or ''} {ex.description or ''}".strip()
            for ex in canonical.job_experiences
        ]
        skill_titles = [sk.title or "" for sk in canonical.skills]

        combined_text = " ".join(
            [
                occ,
                sec_occ,
                domain,
                canonical.descriptions.job_seeker_description_html or "",
                canonical.descriptions.resume_description or "",
                " ".join(edu_titles),
                " ".join(exp_titles),
                " ".join(skill_titles),
                (pdf_text or "")[:3000],
            ]
        )
        norm_combined = _normalize_text(combined_text)

        exp_years = canonical.career.job_experience_year or 0.0
        has_zero_exp = (len(canonical.job_experiences) == 0) and (exp_years <= 0.1)

        # Detect English-dominant PDF text
        latin_chars = len(re.findall(r"[a-zA-Z]", pdf_text or ""))
        persian_chars = len(re.findall(r"[\u0600-\u06FF]", pdf_text or ""))
        is_english_pdf = latin_chars > 120 and latin_chars > (persian_chars * 1.5)

        signals = {
            "occupation_title": occ,
            "second_occupation_title": sec_occ,
            "has_zero_experience": has_zero_exp,
            "experience_count": len(canonical.job_experiences),
            "education_count": len(canonical.educational_records),
            "skill_count": len(canonical.skills),
            "has_profile_photo": bool(canonical.identity.profile_image_url),
            "is_english_pdf": is_english_pdf,
            "gender_code": canonical.identity.gender,
            "has_non_university_degree": any(
                (e.education_level in {0, 40}) or bool(e.is_below_diploma)
                for e in canonical.educational_records
            ),
            "mentions_studying_or_dropout": any(
                kw in norm_combined for kw in ("انصرافی", "ناتمام", "در حال تحصیل", "دانشجو", "مشغول به تحصیل")
            ),
            "mentions_rig_terms": any(
                kw in norm_combined
                for kw in ("واشکول", "سکوبان", "دکل بان", "دکل‌بان", "کمک حفار", "حفار", "roughneck", "derrickman", "driller")
            ),
            "mentions_non_oil_homonym": any(
                kw in norm_combined for kw in ("معدن", "کانال آب", "چاه آب", "مخابرات")
            ),
            "mentions_medical_rig": any(
                kw in norm_combined for kw in ("پرستار", "پزشک", "بهیار", "امدادگر", "درمانگاه")
            ),
            "mentions_service_category_c": any(
                kw in norm_combined for kw in ("آبدارچی", "سرایدار", "نظافتچی", "پیک موتوری", "نگهبان", "حراست")
            ),
            "mentions_technical_trade": any(
                kw in norm_combined for kw in ("جوشکار", "برشکار", "آشپز", "آرماتوربند", "راننده پایه یک", "کارگر فنی", "کارگر ساده")
            ),
            "attachment_kind": attachment_guard.attachment_kind if attachment_guard else "missing_attachment",
            "query_text": norm_combined,
        }
        return signals

    # ------------------------------------------------------------------
    # Stage 2: Hybrid Filtered Retrieval (All GLOBAL + Top 3-5 CONDITIONAL)
    # ------------------------------------------------------------------
    def retrieve_relevant_policies(
        self,
        canonical: CanonicalResume,
        db: Optional[Session] = None,
        attachment_guard: Optional[AttachmentGuardResult] = None,
        pdf_text: str = "",
        top_k: int = 5,
    ) -> Dict[str, Any]:
        """
        Returns all active GLOBAL cards + top `top_k` (3-5) relevant CONDITIONAL cards.
        """
        if not self._cards and db is not None:
            self.initialize(db)

        signals = self.extract_resume_signals(canonical, attachment_guard=attachment_guard, pdf_text=pdf_text)
        query_text = signals["query_text"]
        query_tokens = _tokenize(query_text)

        # Augment query tokens with explicit signal hints
        signal_boost_map = {
            "POL-CND-01": 0.65 if signals["has_zero_experience"] else 0.0,
            "POL-CND-02": 0.60 if signals["has_non_university_degree"] else 0.0,
            "POL-CND-03": 0.70 if signals["mentions_service_category_c"] else 0.0,
            "POL-CND-04": 0.70 if signals["mentions_studying_or_dropout"] else 0.0,
            "POL-CND-05": 0.35 if (signals["occupation_title"] and pdf_text) else 0.0,
            "POL-CND-06": 0.80 if signals["is_english_pdf"] else 0.0,
            "POL-CND-07": 0.85 if signals["mentions_medical_rig"] else 0.0,
            "POL-CND-08": 0.85 if (signals["mentions_rig_terms"] or signals["mentions_non_oil_homonym"]) else 0.0,
            "POL-CND-09": 0.75 if signals["mentions_technical_trade"] else 0.0,
            "POL-CND-10": 0.45,  # Always evaluated for cross-industry oil-tag eligibility
        }

        global_cards: List[PolicyCardSchema] = []
        scored_conditionals: List[Tuple[float, PolicyCardSchema]] = []

        for card in self._cards:
            if card.status != PolicyCardStatus.ACTIVE:
                continue
            if card.scope == PolicyCardScope.GLOBAL:
                global_cards.append(card)
                continue

            # Hybrid score = trigger hits + TF-IDF cosine similarity + signal boost
            trigger_hits = 0
            for trig in card.triggers:
                norm_t = _normalize_text(trig)
                if norm_t and norm_t in query_text:
                    trigger_hits += 1
            trigger_score = min(1.0, trigger_hits * 0.35)
            semantic_score = self._cosine_similarity(query_tokens, card.rule_id)
            boost = signal_boost_map.get(card.rule_id, 0.0)
            total_score = round(trigger_score + (semantic_score * 0.8) + boost, 4)
            scored_conditionals.append((total_score, card))

        scored_conditionals.sort(key=lambda pair: pair[0], reverse=True)
        clamped_k = max(3, min(int(top_k), 5))
        selected_conditionals = [c for score, c in scored_conditionals[:clamped_k] if score > 0.05]
        if len(selected_conditionals) < 3:
            selected_conditionals = [c for _, c in scored_conditionals[:3]]

        return {
            "signals": {k: v for k, v in signals.items() if k != "query_text"},
            "global_cards": global_cards,
            "conditional_cards": selected_conditionals,
            "all_selected_cards": global_cards + selected_conditionals,
            "selected_rule_ids": [c.rule_id for c in (global_cards + selected_conditionals)],
        }

    @staticmethod
    def format_cards_for_prompt(cards: List[PolicyCardSchema]) -> str:
        """Formats selected Policy Cards cleanly for LLM system/user prompt injection."""
        lines: List[str] = ["=== قوانین فعال قانون اساسی ایران اویل جاب (Policy RAG) ==="]
        for c in cards:
            lines.append(f"[{c.rule_id} | {c.scope.value} | v{c.version}] {c.title}")
            lines.append(f"قانون: {c.rule_text}")
            if c.examples:
                lines.append(f"مثال: {' / '.join(c.examples[:2])}")
            lines.append("")
        return "\n".join(lines).strip()

    # ------------------------------------------------------------------
    # Safe Operator CRUD Lifecycle (Conflict Detection + Diff Preview + Re-index)
    # ------------------------------------------------------------------
    def preview_policy_change(
        self,
        db: Session,
        operation: str,
        card_data: Dict[str, Any],
    ) -> PolicyDiffPreview:
        """
        Step 1 & 2 of Safe CRUD: checks existing cards for trigger overlap / semantic conflicts
        and produces a structured old-vs-new Diff Preview without mutating the DB.
        """
        op = operation.strip().upper()
        if op not in {"CREATE", "UPDATE", "DELETE"}:
            raise ValueError(f"عملیات نامعتبر است: {operation}")

        rule_id = str(card_data.get("rule_id") or "").strip()
        if not rule_id:
            raise ValueError("شناسه کارت (`rule_id`) الزامی است.")

        existing_orm = PolicyCardRepo.get_by_id(db, rule_id)
        old_card = _orm_to_schema(existing_orm) if existing_orm else None

        if op == "DELETE":
            if old_card is None:
                raise ValueError(f"کارت `{rule_id}` برای حذف یافت نشد.")
            new_card = old_card.model_copy(update={"status": PolicyCardStatus.DEPRECATED})
            return PolicyDiffPreview(
                operation="DELETE",
                rule_id=rule_id,
                old_card=old_card,
                new_card=new_card,
                conflicting_rule_ids=[],
                conflict_notes=[],
            )

        new_card = PolicyCardSchema(
            rule_id=rule_id,
            scope=PolicyCardScope(card_data.get("scope", "CONDITIONAL")),
            title=str(card_data.get("title") or "").strip(),
            triggers=list(card_data.get("triggers") or []),
            rule_text=str(card_data.get("rule_text") or "").strip(),
            examples=list(card_data.get("examples") or []),
            status=PolicyCardStatus(card_data.get("status", "active")),
            version=(old_card.version + 1) if old_card else 1,
            updated_by=str(card_data.get("updated_by") or "operator"),
        )

        # Conflict Detection against active cards
        active_cards = [_orm_to_schema(c) for c in PolicyCardRepo.list_all(db, include_deprecated=False)]
        new_triggers = {_normalize_text(t) for t in new_card.triggers if _normalize_text(t)}
        new_norm_text = _normalize_text(new_card.rule_text)

        conflicting_ids: List[str] = []
        conflict_notes: List[str] = []

        if op == "CREATE" and old_card is not None:
            conflicting_ids.append(old_card.rule_id)
            conflict_notes.append(f"شناسه `{rule_id}` قبلاً وجود دارد؛ برای تغییر از عملیات UPDATE استفاده کنید.")

        for other in active_cards:
            if other.rule_id == rule_id:
                continue
            other_triggers = {_normalize_text(t) for t in other.triggers if _normalize_text(t)}
            overlap = new_triggers.intersection(other_triggers)
            if not overlap:
                continue

            other_norm_text = _normalize_text(other.rule_text)
            is_contradiction = False
            for set_a, set_b in CONTRADICTION_PAIRS:
                a_in_new = any(kw in new_norm_text for kw in set_a)
                b_in_new = any(kw in new_norm_text for kw in set_b)
                a_in_old = any(kw in other_norm_text for kw in set_a)
                b_in_old = any(kw in other_norm_text for kw in set_b)
                if (a_in_new and b_in_old) or (b_in_new and a_in_old):
                    is_contradiction = True
                    break

            conflicting_ids.append(other.rule_id)
            if is_contradiction:
                conflict_notes.append(
                    f"تعارض احتمالی با کارت {other.rule_id} روی محرک‌های {sorted(overlap)}: "
                    f"دستورالعمل جدید ممکن است با حکم کارت موجود در تضاد باشد."
                )
            else:
                conflict_notes.append(
                    f"همپوشانی محرک‌ها با کارت {other.rule_id} روی کلیدواژه‌های {sorted(overlap)}."
                )

        return PolicyDiffPreview(
            operation=op,
            rule_id=rule_id,
            old_card=old_card,
            new_card=new_card,
            conflicting_rule_ids=conflicting_ids,
            conflict_notes=conflict_notes,
        )

    def commit_policy_change(
        self,
        db: Session,
        operation: str,
        card_data: Dict[str, Any],
        updated_by: str = "operator",
    ) -> PolicyCardSchema:
        """
        Step 3 of Safe CRUD: commits operator-confirmed change, records version snapshot,
        logs audit entry, and immediately re-indexes the Policy RAG engine.
        """
        preview = self.preview_policy_change(db, operation, card_data)
        target = preview.new_card
        if target is None:
            raise ValueError("کارت مقصد برای ذخیره نامعتبر است.")

        saved_orm = PolicyCardRepo.upsert_card(
            db=db,
            rule_id=target.rule_id,
            scope=target.scope.value,
            title=target.title,
            triggers=target.triggers,
            rule_text=target.rule_text,
            examples=target.examples,
            status=target.status.value,
            updated_by=updated_by,
            operation=preview.operation,
        )
        AuditLogRepo.log(
            db=db,
            action_type=f"POLICY_RAG_{preview.operation}",
            status="SUCCESS",
            details={
                "rule_id": target.rule_id,
                "version": saved_orm.version,
                "updated_by": updated_by,
                "conflicting_rule_ids": preview.conflicting_rule_ids,
            },
        )
        self.reindex(db)
        return _orm_to_schema(saved_orm)
