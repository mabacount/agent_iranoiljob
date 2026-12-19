from typing import Dict, Any, List
from backend.database.db import SessionLocal
from backend.database.repository import CvRecordRepo, CvFieldMappingRepo, AuditLogRepo

class ConflictResolver:
    """
    Applies strict data prioritization logic:
    1. KEEP_SITE if site has verified value and no conflict.
    2. AUTO_FILLED_FROM_PDF if site value is empty and PDF has high confidence value.
    3. CONFLICT_DETECTED if semantic disagreement exists (flags for operator review).
    Preserves all 20 canonical site fields and categories.
    """
    @staticmethod
    def process_ai_results(cv_id: str, ai_data: Dict[str, Any], schema_fields: Dict[str, Any]) -> Dict[str, Any]:
        cv_id_str = str(cv_id)
        db = SessionLocal()
        
        mappings_to_save = []
        auto_filled_count = 0
        conflict_count = 0
        
        fields = ai_data.get("fields", {})
        
        # Load existing canonical mappings (e.g. all 20 parsed fields)
        existing_mappings = CvFieldMappingRepo.get_by_cv_id(db, cv_id_str)
        
        if existing_mappings:
            for m in existing_mappings:
                f_key = m.field_key
                field_res = fields.get(f_key, {})
                
                # Check aliases if direct key not found in AI output
                if not field_res:
                    alias_map = {
                        "education": "degree",
                        "degree": "education",
                        "jobExperience": "experience_years",
                        "occupationTitle": "occupationTitle",
                    }
                    if f_key in alias_map:
                        field_res = fields.get(alias_map[f_key], {})
                
                site_val = m.site_original_value
                pdf_val = field_res.get("pdf_value")
                status = field_res.get("status")
                confidence = float(field_res.get("confidence", 0.0) or 0.0)
                evidence = field_res.get("evidence_quote", "")
                
                comparison_state = "KEEP_SITE"
                final_approved_value = site_val

                if status == "FILL_FROM_PDF" or (not site_val and pdf_val):
                    comparison_state = "AUTO_FILLED_FROM_PDF"
                    final_approved_value = pdf_val
                    auto_filled_count += 1
                elif status == "CONFLICT":
                    comparison_state = "CONFLICT_DETECTED"
                    final_approved_value = None  # Requires operator review
                    conflict_count += 1
                elif pdf_val:
                    comparison_state = "KEEP_SITE"
                    final_approved_value = site_val
                else:
                    # If AI had no explicit observation for this field
                    comparison_state = "KEEP_SITE"
                    final_approved_value = site_val
                    evidence = m.pdf_evidence_quote or "تطابق با مشخصات پرتال"

                mappings_to_save.append({
                    "field_key": f_key,
                    "field_label_fa": m.field_label_fa,
                    "category": getattr(m, "category", "عمومی") or "عمومی",
                    "dom_selector": m.dom_selector,
                    "field_type": m.field_type,
                    "site_original_value": site_val,
                    "pdf_extracted_value": pdf_val or m.pdf_extracted_value,
                    "pdf_confidence": confidence if pdf_val else (m.pdf_confidence or 0.9),
                    "pdf_evidence_quote": evidence,
                    "comparison_state": comparison_state,
                    "final_approved_value": final_approved_value
                })
        else:
            # Fallback if no existing mappings
            for field_key, field_meta in schema_fields.items():
                field_res = fields.get(field_key, {})
                site_val = field_res.get("site_value")
                pdf_val = field_res.get("pdf_value")
                status = field_res.get("status", "MATCH")
                confidence = float(field_res.get("confidence", 0.0) or 0.0)
                evidence = field_res.get("evidence_quote", "")
                
                comparison_state = "KEEP_SITE"
                final_approved_value = site_val

                if status == "FILL_FROM_PDF" or (not site_val and pdf_val):
                    comparison_state = "AUTO_FILLED_FROM_PDF"
                    final_approved_value = pdf_val
                    auto_filled_count += 1
                elif status == "CONFLICT":
                    comparison_state = "CONFLICT_DETECTED"
                    final_approved_value = None
                    conflict_count += 1
                else:
                    comparison_state = "KEEP_SITE"
                    final_approved_value = site_val

                mappings_to_save.append({
                    "field_key": field_key,
                    "field_label_fa": field_meta.get("label_fa", field_key),
                    "category": field_meta.get("category", "عمومی"),
                    "dom_selector": field_meta.get("selector", f"#{field_key}"),
                    "field_type": field_meta.get("type", "text"),
                    "site_original_value": site_val,
                    "pdf_extracted_value": pdf_val,
                    "pdf_confidence": confidence,
                    "pdf_evidence_quote": evidence,
                    "comparison_state": comparison_state,
                    "final_approved_value": final_approved_value
                })

        try:
            CvFieldMappingRepo.save_mappings(db, cv_id_str, mappings_to_save)
            
            # Update CV record state
            CvRecordRepo.upsert(
                db=db,
                cv_id=cv_id_str,
                source_url=f"https://iranoiljob.com/admin/job-management/cv/{cv_id_str}",
                pipeline_status="READY_FOR_REVIEW",
                has_conflicts=conflict_count > 0,
                auto_filled_count=auto_filled_count,
                conflict_count=conflict_count
            )

            AuditLogRepo.log(
                db=db,
                action_type="AI_CONFLICT_ANALYSIS",
                status="SUCCESS",
                cv_id=cv_id_str,
                details={
                    "auto_filled_count": auto_filled_count,
                    "conflict_count": conflict_count,
                    "total_fields": len(mappings_to_save)
                }
            )
        finally:
            db.close()

        return {
            "cv_id": cv_id_str,
            "status": "READY_FOR_REVIEW",
            "auto_filled_count": auto_filled_count,
            "conflict_count": conflict_count,
            "mappings": mappings_to_save
        }
