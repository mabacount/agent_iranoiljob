"""
Conflict Resolver & Non-Destructive Diff Engine (Production 1 — v2.1).

Critical Audit & PO Guarantees:
- Real `None` comparison (never Persian placeholder strings like "ثبت نشده").
- Zero fabricated confidence: never replaces missing confidence with fake `0.9` or `0.95`.
- Confidence threshold gating: only marks `AUTO_FILLED_FROM_PDF` when `confidence >= CONFIDENCE_THRESHOLD` (0.85);
  below threshold is routed to `CONFLICT_DETECTED` for operator HITL review.
- Strict Second Occupation Preservation (Turn-2 Locked Requirement):
  `secondOccupationId`, `secondOccupationTitle`, and `secondJobPositionTypeRefId` are ALWAYS
  locked as read-only passthrough (`READ_ONLY_PASSTHROUGH`) so editing the first occupation
  can NEVER clear, null, or mutate the user's second occupation!
- Computes `is_major_edit` for QA / `PILOT_MODE` routing.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from backend.config import CONFIDENCE_THRESHOLD
from backend.database.db import SessionLocal
from backend.database.repository import AuditLogRepo, CvFieldMappingRepo, CvRecordRepo
from backend.schemas.canonical import CanonicalResume, MetaSection, SanitizationResult

# Fields strictly protected from AI modification in Production 1 (displayed read-only in Diff)
READ_ONLY_PASSTHROUGH_FIELDS = {
    "secondOccupationId",
    "secondOccupationTitle",
    "secondJobPositionTypeRefId",
    "secondJobPositionTypeRefTitle",
    "resumeId",
    "jobSeekerId",
}

# Fields considered "major edits" when changed by AI
MAJOR_EDIT_FIELDS = {
    "occupationTitle",
    "occupationId",
    "education",
    "degree",
    "major",
    "jobExperience",
    "experience_years",
    "fullName",
}

FIELD_ALIAS_MAP = {
    "education": "degree",
    "degree": "education",
    "jobExperience": "experience_years",
    "occupationTitle": "occupationTitle",
    "aboutMe": "jobSeekerDescription",
    "jobSeekerDescription": "aboutMe",
}


def _clean_val(val: Any) -> Optional[str]:
    """Normalizes empty/whitespace/placeholder values to real `None`."""
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in ("null", "none", "n/a", "-", "ثبت نشده", "نامشخص"):
        return None
    return s


class ConflictResolver:
    """
    Compares site canonical fields against AI extraction + sanitization results,
    producing operator-reviewable Diff mappings without fabricating confidence or
    touching read-only passthrough fields (`secondOccupation*`).
    """

    @staticmethod
    def build_diff_mappings(
        canonical: CanonicalResume,
        ai_data: Dict[str, Any],
        schema_fields: Dict[str, Any],
        sanitization_result: Optional[SanitizationResult] = None,
        existing_mappings: Optional[List[Any]] = None,
        confidence_threshold: Optional[float] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """
        Pure-Python Diff builder (testable without DB).
        Returns `(mappings_to_save, summary_stats)`.
        """
        threshold = CONFIDENCE_THRESHOLD if confidence_threshold is None else float(confidence_threshold)
        ai_fields = (ai_data or {}).get("fields") or {}
        ai_failed = bool((ai_data or {}).get("ai_failed", False))

        mappings_to_save: List[Dict[str, Any]] = []
        auto_filled_count = 0
        conflict_count = 0
        sanitized_count = 0
        major_edit_fields_changed: List[str] = []

        # Build canonical site lookup for read-only & baseline values
        canonical_values: Dict[str, Optional[str]] = {
            "fullName": _clean_val(canonical.identity.full_name),
            "occupationTitle": _clean_val(canonical.career.occupation_title),
            "secondOccupationTitle": _clean_val(canonical.career.second_occupation_title),
            "secondOccupationId": (
                str(canonical.career.second_occupation_id)
                if canonical.career.second_occupation_id is not None
                else None
            ),
            "mobile": _clean_val(canonical.contact.mobile),
            "email": _clean_val(canonical.contact.email),
            "aboutMe": _clean_val(canonical.descriptions.job_seeker_description_html),
            "resumeDescription": _clean_val(canonical.descriptions.resume_description),
        }

        sanitized_about = None
        if sanitization_result and "descriptions.job_seeker_description_html" in sanitization_result.cleaned_fields:
            sanitized_about = sanitization_result.cleaned_fields["descriptions.job_seeker_description_html"]

        source_items: List[Dict[str, Any]] = []
        if existing_mappings:
            for m in existing_mappings:
                source_items.append(
                    {
                        "field_key": m.field_key,
                        "field_label_fa": m.field_label_fa,
                        "category": getattr(m, "category", "عمومی") or "عمومی",
                        "dom_selector": m.dom_selector,
                        "field_type": m.field_type,
                        "site_original_value": _clean_val(m.site_original_value),
                        "prev_pdf_value": _clean_val(m.pdf_extracted_value),
                        "prev_confidence": m.pdf_confidence,
                        "prev_evidence": m.pdf_evidence_quote or "",
                    }
                )
        else:
            for f_key, meta in (schema_fields or {}).items():
                source_items.append(
                    {
                        "field_key": f_key,
                        "field_label_fa": meta.get("label_fa", f_key),
                        "category": meta.get("category", "عمومی"),
                        "dom_selector": meta.get("selector", f"#{f_key}"),
                        "field_type": meta.get("type", "text"),
                        "site_original_value": canonical_values.get(f_key),
                        "prev_pdf_value": None,
                        "prev_confidence": 0.0,
                        "prev_evidence": "",
                    }
                )

        # Ensure secondOccupationTitle is ALWAYS present in Diff (read-only) if user has one
        existing_keys = {item["field_key"] for item in source_items}
        if canonical.career.second_occupation_title and "secondOccupationTitle" not in existing_keys:
            source_items.append(
                {
                    "field_key": "secondOccupationTitle",
                    "field_label_fa": "عنوان شغلی دوم (فقط خواندنی — بدون تغییر)",
                    "category": "شغلی",
                    "dom_selector": "#secondOccupationTitle",
                    "field_type": "text",
                    "site_original_value": canonical.career.second_occupation_title,
                    "prev_pdf_value": None,
                    "prev_confidence": 1.0,
                    "prev_evidence": "حفظ خودکار عنوان شغلی دوم (قانون Production 1)",
                }
            )

        for item in source_items:
            f_key = item["field_key"]
            site_val = item["site_original_value"]

            # Strictly protect read-only passthrough fields (`secondOccupation*`)
            if f_key in READ_ONLY_PASSTHROUGH_FIELDS:
                mappings_to_save.append(
                    {
                        "field_key": f_key,
                        "field_label_fa": item["field_label_fa"],
                        "category": item["category"],
                        "dom_selector": item["dom_selector"],
                        "field_type": item["field_type"],
                        "site_original_value": site_val,
                        "pdf_extracted_value": site_val,
                        "pdf_confidence": 1.0 if site_val is not None else 0.0,
                        "pdf_evidence_quote": "فیلد محافظت‌شده (فقط خواندنی — عیناً به سایت پاس داده می‌شود)",
                        "comparison_state": "KEEP_SITE",
                        "final_approved_value": site_val,
                    }
                )
                continue

            # Handle sanitized `aboutMe` / `jobSeekerDescription`
            if f_key in ("aboutMe", "jobSeekerDescription") and sanitized_about is not None and sanitized_about != site_val:
                sanitized_count += 1
                mappings_to_save.append(
                    {
                        "field_key": f_key,
                        "field_label_fa": item["field_label_fa"],
                        "category": item["category"],
                        "dom_selector": item["dom_selector"],
                        "field_type": item["field_type"],
                        "site_original_value": site_val,
                        "pdf_extracted_value": sanitized_about,
                        "pdf_confidence": 1.0,
                        "pdf_evidence_quote": "پاکسازی ادبیات التماسی/معیشتی یا ادعای فامیلی (POL-GLB-03)",
                        "comparison_state": "AUTO_FILLED_FROM_PDF",
                        "final_approved_value": sanitized_about,
                    }
                )
                continue

            field_res = ai_fields.get(f_key)
            if not field_res and f_key in FIELD_ALIAS_MAP:
                field_res = ai_fields.get(FIELD_ALIAS_MAP[f_key])
            field_res = field_res or {}

            pdf_val = _clean_val(field_res.get("pdf_value"))
            status = str(field_res.get("status") or "MATCH").upper()
            try:
                confidence = max(0.0, min(1.0, float(field_res.get("confidence", 0.0) or 0.0)))
            except (TypeError, ValueError):
                confidence = 0.0
            evidence = str(field_res.get("evidence_quote") or "").strip()

            comparison_state = "KEEP_SITE"
            final_approved_value = site_val

            if not ai_failed and pdf_val is not None:
                if status == "CONFLICT" or (site_val is not None and site_val != pdf_val and status != "MATCH"):
                    comparison_state = "CONFLICT_DETECTED"
                    final_approved_value = None  # Requires explicit operator choice
                    conflict_count += 1
                    if f_key in MAJOR_EDIT_FIELDS:
                        major_edit_fields_changed.append(f_key)
                elif site_val is None and (status == "FILL_FROM_PDF" or pdf_val is not None):
                    if confidence >= threshold:
                        comparison_state = "AUTO_FILLED_FROM_PDF"
                        final_approved_value = pdf_val
                        auto_filled_count += 1
                        if f_key in MAJOR_EDIT_FIELDS:
                            major_edit_fields_changed.append(f_key)
                    else:
                        # Below threshold -> NEVER auto-fill blindly; route to operator conflict review
                        comparison_state = "CONFLICT_DETECTED"
                        final_approved_value = None
                        conflict_count += 1
                        evidence = f"[اطمینان پایین: {confidence:.2f} < {threshold:.2f}] {evidence}".strip()
                else:
                    comparison_state = "KEEP_SITE"
                    final_approved_value = site_val
            else:
                comparison_state = "KEEP_SITE"
                final_approved_value = site_val
                if not evidence:
                    evidence = item["prev_evidence"] or ""

            mappings_to_save.append(
                {
                    "field_key": f_key,
                    "field_label_fa": item["field_label_fa"],
                    "category": item["category"],
                    "dom_selector": item["dom_selector"],
                    "field_type": item["field_type"],
                    "site_original_value": site_val,
                    "pdf_extracted_value": pdf_val,
                    "pdf_confidence": confidence,
                    "pdf_evidence_quote": evidence,
                    "comparison_state": comparison_state,
                    "final_approved_value": final_approved_value,
                }
            )

        is_major_edit = bool(
            len(major_edit_fields_changed) > 0
            or auto_filled_count >= 3
            or len((ai_data or {}).get("extracted_experiences") or []) > 0
        )

        stats = {
            "auto_filled_count": auto_filled_count,
            "conflict_count": conflict_count,
            "sanitized_count": sanitized_count,
            "is_major_edit": is_major_edit,
            "major_edit_fields": major_edit_fields_changed,
            "second_occupation_preserved": canonical.career.second_occupation_title,
        }
        return mappings_to_save, stats

    @staticmethod
    def process_ai_results(
        cv_id: str,
        ai_data: Dict[str, Any],
        schema_fields: Dict[str, Any],
        canonical: Optional[CanonicalResume] = None,
        sanitization_result: Optional[SanitizationResult] = None,
    ) -> Dict[str, Any]:
        """Persists resolved Diff mappings into SQLite and updates audit trail."""
        cv_id_str = str(cv_id)
        db = SessionLocal()
        try:
            existing_mappings = CvFieldMappingRepo.get_by_cv_id(db, cv_id_str)
            if canonical is None:
                # Reconstruct minimal CanonicalResume if caller didn't pass one
                cv_rec = CvRecordRepo.get_by_cv_id(db, cv_id_str)
                canonical = CanonicalResume(meta=MetaSection(resume_id=int(cv_id_str) if cv_id_str.isdigit() else 0))
                if cv_rec:
                    canonical.meta.resume_id = int(cv_id_str) if cv_id_str.isdigit() else 0
                    canonical.identity.full_name = cv_rec.candidate_name
                    canonical.career.occupation_title = cv_rec.occupation_title
                    canonical.career.second_occupation_id = cv_rec.second_occupation_id
                    canonical.career.second_occupation_title = cv_rec.second_occupation_title

            mappings_to_save, stats = ConflictResolver.build_diff_mappings(
                canonical=canonical,
                ai_data=ai_data,
                schema_fields=schema_fields,
                sanitization_result=sanitization_result,
                existing_mappings=existing_mappings,
            )

            CvFieldMappingRepo.bulk_replace_mappings(db, cv_id_str, mappings_to_save)

            # Never set APPROVED automatically — always wait for operator HITL gate!
            next_local_status = "NEEDS_REVIEW"
            CvRecordRepo.update_status(
                db,
                cv_id_str,
                local_status=next_local_status,
                ai_summary=(ai_data or {}).get("summary_note_fa") or "",
                confidence_score=(ai_data or {}).get("overall_extraction_confidence"),
            )

            AuditLogRepo.log_event(
                db,
                action="CONFLICT_RESOLUTION_COMPLETED",
                cv_id=cv_id_str,
                details=(
                    f"auto_filled={stats['auto_filled_count']}, "
                    f"conflicts={stats['conflict_count']}, "
                    f"sanitized={stats['sanitized_count']}, "
                    f"major_edit={stats['is_major_edit']}"
                ),
            )
            return {
                "cv_id": cv_id_str,
                "local_status": next_local_status,
                **stats,
            }
        finally:
            db.close()
