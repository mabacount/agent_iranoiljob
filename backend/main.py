import os
import json
from pathlib import Path
from typing import Optional, Dict, Any, List
from fastapi import FastAPI, Depends, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.config import ROOT_DIR, VAULT_DIR, PDFS_DIR, SYNTHETIC_DIR
from backend.database.db import get_db, init_db
from backend.database.models import CvRecord, CvBackup, CvFieldMapping, AuditLog, SystemConfig
from backend.database.repository import SystemConfigRepo, CvRecordRepo, CvBackupRepo, CvFieldMappingRepo, AuditLogRepo
from backend.security.sandbox_guard import SandboxSecurityError, BackupMissingError
from backend.rpa.toy_seeder import ToySeeder
from backend.rpa.writer import CvWriter
from backend.ai.lmstudio_client import LmStudioClient
from backend.security.system_logger import SystemLogger

init_db()

app = FastAPI(
    title="IranOilJob CV Copilot",
    description="دستیار هوشمند بررسی، پردازش و همگام‌سازی رزومه‌ها با پروتکل ایمنی صفر",
    version="2.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Pydantic Request Models
class ApproveFieldRequest(BaseModel):
    field_key: str
    approved_value: str

class InjectRequest(BaseModel):
    dry_run: Optional[bool] = None

class ConfigUpdateRequest(BaseModel):
    sandbox_mode: Optional[bool] = None
    write_dry_run: Optional[bool] = None
    llm_provider: Optional[str] = None  # "local" | "antigravity_cli" | "openai_api"
    ai_model_name: Optional[str] = None
    ai_endpoint: Optional[str] = None
    ai_api_key: Optional[str] = None
    antigravity_cli_cmd: Optional[str] = None
    ai_timeout_seconds: Optional[int] = None
    use_vision: Optional[bool] = None

class SelectModelRequest(BaseModel):
    model_name: str
    use_vision: Optional[bool] = True
    provider: Optional[str] = None

# --- API Endpoints ---

@app.get("/api/status")
def get_system_status(db: Session = Depends(get_db)):
    is_sandbox = SystemConfigRepo.is_sandbox_mode(db)
    is_dry_run = SystemConfigRepo.is_dry_run(db)
    allowed_ids = SystemConfigRepo.get_allowed_sandbox_ids(db)
    ai_model = SystemConfigRepo.get_value(db, "ai_model_name", "gemma-4-e4b-uncensored-hauhaucs-aggressive")
    use_vision_val = SystemConfigRepo.get_value(db, "ai_use_vision", "true")
    use_vision = (str(use_vision_val).lower() == "true")
    
    ai_client = LmStudioClient(model_name=ai_model, use_vision=use_vision)

    total_cvs = db.query(CvRecord).count()
    real_cvs = db.query(CvRecord).filter(CvRecord.is_test_sandbox == False).count()
    toy_cvs = db.query(CvRecord).filter(CvRecord.is_test_sandbox == True).count()
    waiting_ai = db.query(CvRecord).filter(CvRecord.pipeline_status == "DOWNLOADED_WAITING_AI").count()
    ready_review = db.query(CvRecord).filter(CvRecord.pipeline_status == "READY_FOR_REVIEW").count()
    completed = db.query(CvRecord).filter(CvRecord.pipeline_status == "COMPLETED").count()

    return {
        "sandbox_mode": is_sandbox,
        "write_dry_run": is_dry_run,
        "allowed_test_cv_ids": allowed_ids,
        "ai_model": ai_model,
        "llm_provider": ai_client.provider,
        "use_vision": use_vision,
        "ai_server_online": ai_client.is_available(),
        "lm_studio_online": ai_client.is_lm_studio_available(),
        "antigravity_cli_online": ai_client.is_antigravity_cli_available(),
        "stats": {
            "total_cvs": total_cvs,
            "real_cvs": real_cvs,
            "toy_cvs": toy_cvs,
            "waiting_ai": waiting_ai,
            "ready_review": ready_review,
            "completed": completed
        }
    }

@app.get("/api/ai/models")
def get_ai_models(db: Session = Depends(get_db)):
    ai_client = LmStudioClient()
    models = ai_client.get_available_models()
    curr_model = SystemConfigRepo.get_value(db, "ai_model_name", "gemma-4-e4b-uncensored-hauhaucs-aggressive")
    vis_val = SystemConfigRepo.get_value(db, "ai_use_vision", "true")
    use_vision = (str(vis_val).lower() == "true")

    return {
        "online": (len(models) > 0 or ai_client.is_available()),
        "provider": ai_client.provider,
        "lm_studio_online": ai_client.is_lm_studio_available(),
        "antigravity_cli_online": ai_client.is_antigravity_cli_available(),
        "current_model": curr_model,
        "use_vision": use_vision,
        "models": models
    }

@app.post("/api/ai/select-model")
def select_ai_model(req: SelectModelRequest, db: Session = Depends(get_db)):
    provider = req.provider
    if provider is None:
        provider = "antigravity_cli" if req.model_name.startswith("agy:") else "local"
    if provider not in ("local", "antigravity_cli", "openai_api"):
        raise HTTPException(status_code=400, detail="llm_provider نامعتبر است.")

    SystemConfigRepo.set_value(db, "llm_provider", provider)
    SystemConfigRepo.set_value(db, "ai_model_name", req.model_name)
    if req.use_vision is not None:
        SystemConfigRepo.set_value(db, "ai_use_vision", "true" if req.use_vision else "false")
    
    SystemLogger.success(
        f"مدل فعال هوش مصنوعی به '{req.model_name}' (سرویس‌دهنده: {provider}) تنظیم شد (بینایی ماشین: {'فعال' if req.use_vision else 'غیرفعال'}).",
        module="AI_CONFIG"
    )
    AuditLogRepo.log(
        db=db,
        action_type="AI_MODEL_CHANGED",
        status="SUCCESS",
        details={"model_name": req.model_name, "provider": provider, "use_vision": req.use_vision}
    )
    return {"success": True, "model_name": req.model_name, "provider": provider, "use_vision": req.use_vision}

@app.post("/api/ai/test-model")
def test_ai_model(db: Session = Depends(get_db)):
    curr_model = SystemConfigRepo.get_value(db, "ai_model_name", "gemma-4-e4b-uncensored-hauhaucs-aggressive")
    ai_client = LmStudioClient(model_name=curr_model)
    return ai_client.test_model_response()

@app.post("/api/system/reset-demo")
def reset_demo_environment(db: Session = Depends(get_db)):
    """
    Purges all downloaded/scraped non-sandbox CVs, clears PDF downloads folder,
    re-seeds the 2 clean toy candidates for presentation to employer.
    """
    SystemLogger.info("شروع عملیات پاکسازی و ریست دمو جهت ارائه به کارفرما...", module="RESET")
    
    # Identify non-sandbox records
    non_sandbox_cvs = db.query(CvRecord).filter(CvRecord.is_test_sandbox == False).all()
    deleted_count = len(non_sandbox_cvs)

    for cv in non_sandbox_cvs:
        if cv.file_path and os.path.exists(cv.file_path):
            try:
                if str(PDFS_DIR) in str(Path(cv.file_path).resolve()):
                    os.remove(cv.file_path)
            except Exception:
                pass
        
        db.query(CvFieldMapping).filter(CvFieldMapping.cv_id == cv.cv_id).delete()
        db.query(CvBackup).filter(CvBackup.cv_id == cv.cv_id).delete()
        db.delete(cv)

    db.commit()

    # Clean orphan pdfs in PDFS_DIR
    if PDFS_DIR.exists():
        for p in PDFS_DIR.glob("*.pdf"):
            try:
                p.unlink()
            except Exception:
                pass

    # Re-seed toy candidates for seamless sandbox demonstration
    run_seeder(db)

    AuditLogRepo.log(
        db=db,
        action_type="DEMO_ENVIRONMENT_RESET",
        status="SUCCESS",
        details={"deleted_non_sandbox_records": deleted_count}
    )

    SystemLogger.success(
        f"محیط دمو پاکسازی شد ({deleted_count} رزومه پاک شد). سیستم به وضعیت اولیه بازگشت و آماده خزش زنده است.",
        module="RESET"
    )

    return {
        "success": True,
        "deleted_count": deleted_count,
        "message": f"محیط دمو با موفقیت ریست شد. {deleted_count} رزومه دانلود شده پاک شد و سیستم به حالت اولیه بازگشت."
    }

@app.get("/api/cvs")
def list_cvs(status: Optional[str] = None, limit: int = 100, offset: int = 0, db: Session = Depends(get_db)):
    query = db.query(CvRecord)
    if status:
        query = query.filter(CvRecord.pipeline_status == status)
    cvs = query.order_by(CvRecord.discovered_at.desc()).offset(offset).limit(limit).all()
    
    return [
        {
            "cv_id": c.cv_id,
            "applicant_name": c.applicant_name or f"کارجو #{c.cv_id}",
            "source_url": c.source_url,
            "is_test_sandbox": c.is_test_sandbox,
            "pipeline_status": c.pipeline_status,
            "has_conflicts": c.has_conflicts,
            "auto_filled_count": c.auto_filled_count,
            "conflict_count": c.conflict_count,
            "has_personal_cv": bool(c.has_personal_cv),
            "personal_filename": c.personal_filename,
            "discovered_at": c.discovered_at.isoformat() if c.discovered_at else None,
            "updated_at": c.updated_at.isoformat() if c.updated_at else None
        }
        for c in cvs
    ]

@app.get("/api/cvs/{cv_id}")
def get_cv_detail(cv_id: str, db: Session = Depends(get_db)):
    rec = CvRecordRepo.get(db, cv_id)
    if not rec:
        raise HTTPException(status_code=404, detail="رزومه یافت نشد.")

    mappings = CvFieldMappingRepo.get_by_cv_id(db, cv_id)
    # If mappings not created yet, dynamically auto-populate from backup/site state!
    if not mappings:
        backup = CvBackupRepo.get_latest(db, cv_id)
        if backup and backup.form_state_json:
            try:
                raw_data = json.loads(backup.form_state_json)
                from backend.rpa.cv_parser import parse_candidate_fields
                parsed = parse_candidate_fields(raw_data)
                initial_mappings = []
                for fld in parsed["fields"]:
                    cmp_state = "WAITING_AI" if rec.has_personal_cv else "KEEP_SITE"
                    initial_mappings.append({
                        "field_key": fld["key"],
                        "field_label_fa": fld["label_fa"],
                        "category": fld["category"],
                        "dom_selector": f"input[name='{fld['key']}']",
                        "field_type": "text",
                        "site_original_value": fld["value"] or "",
                        "pdf_extracted_value": None if rec.has_personal_cv else fld["value"],
                        "pdf_confidence": 1.0 if not rec.has_personal_cv else 0.0,
                        "pdf_evidence_quote": "ثبت مستقیم در فرم پرتال (فاقد رزومه شخصی)" if not rec.has_personal_cv else "",
                        "comparison_state": cmp_state,
                        "final_approved_value": fld["value"] if not rec.has_personal_cv else None
                    })
                CvFieldMappingRepo.save_mappings(db, cv_id, initial_mappings)
                mappings = CvFieldMappingRepo.get_by_cv_id(db, cv_id)
            except Exception:
                pass

    backups = db.query(CvBackup).filter(CvBackup.cv_id == str(cv_id)).order_by(CvBackup.backup_id.desc()).all()
    has_backup = CvBackupRepo.has_verified_backup(db, cv_id)

    return {
        "record": {
            "cv_id": rec.cv_id,
            "applicant_name": rec.applicant_name or f"کارجو #{rec.cv_id}",
            "source_url": rec.source_url,
            "is_test_sandbox": rec.is_test_sandbox,
            "pipeline_status": rec.pipeline_status,
            "has_conflicts": rec.has_conflicts,
            "auto_filled_count": rec.auto_filled_count,
            "conflict_count": rec.conflict_count,
            "has_personal_cv": bool(rec.has_personal_cv),
            "personal_filename": rec.personal_filename,
            "personal_pdf_path": rec.personal_pdf_path,
            "oiljob_pdf_path": rec.oiljob_pdf_path,
            "file_path": rec.file_path,
            "is_valid_pdf": rec.is_valid_pdf,
            "has_verified_backup": has_backup
        },
        "mappings": [
            {
                "field_key": m.field_key,
                "field_label_fa": m.field_label_fa,
                "category": getattr(m, "category", "عمومی") or "عمومی",
                "dom_selector": m.dom_selector,
                "field_type": m.field_type,
                "site_original_value": m.site_original_value,
                "pdf_extracted_value": m.pdf_extracted_value,
                "pdf_confidence": m.pdf_confidence,
                "pdf_evidence_quote": m.pdf_evidence_quote,
                "comparison_state": m.comparison_state,
                "final_approved_value": m.final_approved_value
            }
            for m in mappings
        ],
        "backups_count": len(backups)
    }

@app.get("/api/cvs/{cv_id}/pdf")
def get_cv_pdf(cv_id: str, view_type: Optional[str] = "auto", db: Session = Depends(get_db)):
    rec = CvRecordRepo.get(db, cv_id)
    if not rec:
        raise HTTPException(status_code=404, detail="رزومه یافت نشد.")

    target_path = None
    if view_type == "oiljob" and rec.oiljob_pdf_path and os.path.exists(rec.oiljob_pdf_path):
        target_path = rec.oiljob_pdf_path
    elif view_type == "personal" and rec.personal_pdf_path and os.path.exists(rec.personal_pdf_path):
        target_path = rec.personal_pdf_path
    else:
        # Auto: prefer personal if exists, else oiljob, else file_path
        if rec.personal_pdf_path and os.path.exists(rec.personal_pdf_path):
            target_path = rec.personal_pdf_path
        elif rec.oiljob_pdf_path and os.path.exists(rec.oiljob_pdf_path):
            target_path = rec.oiljob_pdf_path
        elif rec.file_path and os.path.exists(rec.file_path):
            target_path = rec.file_path

    if not target_path or not os.path.exists(target_path):
        pdf1 = SYNTHETIC_DIR / "toy_applicant_1_complete.pdf"
        if pdf1.exists():
            return FileResponse(str(pdf1), media_type="application/pdf")
        raise HTTPException(status_code=404, detail="فایل PDF یافت نشد.")

    return FileResponse(target_path, media_type="application/pdf")

@app.post("/api/cvs/{cv_id}/approve")
def approve_field(cv_id: str, req: ApproveFieldRequest, db: Session = Depends(get_db)):
    m = db.query(CvFieldMapping).filter(
        CvFieldMapping.cv_id == str(cv_id),
        CvFieldMapping.field_key == req.field_key
    ).first()
    if not m:
        raise HTTPException(status_code=404, detail="فیلد یافت نشد.")

    m.final_approved_value = req.approved_value
    m.comparison_state = "RESOLVED_BY_OPERATOR"
    db.commit()

    AuditLogRepo.log(
        db=db,
        action_type="OPERATOR_FIELD_APPROVAL",
        status="SUCCESS",
        cv_id=cv_id,
        details={"field_key": req.field_key, "approved_val": req.approved_value}
    )
    return {"success": True, "field_key": req.field_key, "final_value": req.approved_value}

@app.post("/api/cvs/{cv_id}/inject")
def inject_to_site(cv_id: str, req: InjectRequest, db: Session = Depends(get_db)):
    dry_run = req.dry_run if req.dry_run is not None else SystemConfigRepo.is_dry_run(db)

    mappings = CvFieldMappingRepo.get_by_cv_id(db, cv_id)
    fields_to_inject = {m.field_key: (m.final_approved_value or m.site_original_value) for m in mappings}

    class MockTargetPage:
        def query_selector(self, s):
            return None
        def evaluate(self, s, el=None):
            return True

    try:
        res = CvWriter.write_fields_to_site(
            page=MockTargetPage(),
            cv_id=cv_id,
            fields_to_write=fields_to_inject,
            dry_run=dry_run
        )
        return res
    except SandboxSecurityError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except BackupMissingError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/cvs/{cv_id}/rollback")
def rollback_cv(cv_id: str, db: Session = Depends(get_db)):
    class MockTargetPage:
        def evaluate(self, s, state=None):
            return True

    try:
        res = CvWriter.rollback(page=MockTargetPage(), cv_id=cv_id)
        return res
    except SandboxSecurityError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/seeder/run")
def run_seeder(db: Session = Depends(get_db)):
    pdf1, pdf2 = ToySeeder.generate_synthetic_pdfs()
    
    toy_ids = ["999001", "999002"]
    for idx, tid in enumerate(toy_ids):
        SystemConfigRepo.add_allowed_sandbox_id(db, tid)
        pdf_path = str(pdf1 if idx == 0 else pdf2)
        
        has_conflict = (idx == 1)
        auto_count = 4 if idx == 0 else 2
        conf_count = 0 if idx == 0 else 2

        rec = CvRecordRepo.upsert(
            db=db,
            cv_id=tid,
            source_url=f"https://iranoiljob.com/admin/job-management/cv/{tid}",
            applicant_name="علی رضایی (مهندس ارشد حفاری)" if idx == 0 else "رضا مرادی (سرپرست فرآیند پتروشیمی)",
            is_test_sandbox=True,
            file_path=pdf_path,
            personal_pdf_path=pdf_path,
            oiljob_pdf_path=pdf_path,
            has_personal_cv=True,
            personal_filename="toy_resume.pdf",
            file_extension=".pdf",
            is_valid_pdf=True,
            pipeline_status="READY_FOR_REVIEW",
            has_conflicts=has_conflict,
            auto_filled_count=auto_count,
            conflict_count=conf_count
        )
        
        initial_form = {
            "fullName": "علی رضایی" if idx == 0 else "رضا مرادی",
            "degree": "کارشناسی ارشد مهندسی نفت" if idx == 0 else "کارشناسی شیمی کاربردی (Bachelor)",
            "experience": "" if idx == 0 else "2",
            "email": "",
            "mobile": "",
            "skills": ""
        }
        CvBackupRepo.create(
            db=db,
            cv_id=tid,
            dom_path=str(pdf_path),
            screenshot_path=str(pdf_path),
            form_state=initial_form,
            state_hash=f"golden_state_hash_{tid}"
        )

        if idx == 0:
            mappings_1 = [
                {
                    "field_key": "fullName", "field_label_fa": "نام و نام خانوادگی", "category": "اطلاعات فردی",
                    "dom_selector": "input[name='fullName']", "field_type": "text",
                    "site_original_value": "علی رضایی", "pdf_extracted_value": "Ali Rezai",
                    "pdf_confidence": 0.98, "pdf_evidence_quote": "Ali Rezai - Senior Drilling Fluids Specialist",
                    "comparison_state": "KEEP_SITE", "final_approved_value": "علی رضایی"
                },
                {
                    "field_key": "mobile", "field_label_fa": "شماره موبایل", "category": "اطلاعات تماس",
                    "dom_selector": "input[name='mobile']", "field_type": "text",
                    "site_original_value": "", "pdf_extracted_value": "09121112233",
                    "pdf_confidence": 0.99, "pdf_evidence_quote": "Mobile: 09121112233",
                    "comparison_state": "AUTO_FILLED_FROM_PDF", "final_approved_value": "09121112233"
                },
                {
                    "field_key": "email", "field_label_fa": "پست الکترونیکی", "category": "اطلاعات تماس",
                    "dom_selector": "input[name='email']", "field_type": "text",
                    "site_original_value": "", "pdf_extracted_value": "ali.rezai.test@example.com",
                    "pdf_confidence": 0.99, "pdf_evidence_quote": "ali.rezai.test@example.com",
                    "comparison_state": "AUTO_FILLED_FROM_PDF", "final_approved_value": "ali.rezai.test@example.com"
                },
                {
                    "field_key": "degree", "field_label_fa": "مقطع تحصیلی", "category": "تحصیلات",
                    "dom_selector": "select[name='degree']", "field_type": "select",
                    "site_original_value": "کارشناسی ارشد مهندسی نفت", "pdf_extracted_value": "کارشناسی ارشد (M.Sc.)",
                    "pdf_confidence": 0.95, "pdf_evidence_quote": "M.Sc. in Petroleum Drilling Engineering, University of Tehran",
                    "comparison_state": "KEEP_SITE", "final_approved_value": "کارشناسی ارشد مهندسی نفت"
                },
                {
                    "field_key": "experience", "field_label_fa": "سابقه کار (سال)", "category": "شغل و انتظارات",
                    "dom_selector": "input[name='experience']", "field_type": "number",
                    "site_original_value": "", "pdf_extracted_value": "8",
                    "pdf_confidence": 0.96, "pdf_evidence_quote": "Work Experience (Total: 8 Years)",
                    "comparison_state": "AUTO_FILLED_FROM_PDF", "final_approved_value": "8"
                },
                {
                    "field_key": "skills", "field_label_fa": "مهارت‌های تخصصی و نرم‌افزارها", "category": "مهارت‌ها",
                    "dom_selector": "textarea[name='skills']", "field_type": "textarea",
                    "site_original_value": "", "pdf_extracted_value": "PROSPER, PIPESIM, Eclipse, Petrel, BOSIET, IWCF",
                    "pdf_confidence": 0.95, "pdf_evidence_quote": "Software: PROSPER, PIPESIM, Eclipse, Petrel - Certifications: BOSIET, IWCF",
                    "comparison_state": "AUTO_FILLED_FROM_PDF", "final_approved_value": "PROSPER, PIPESIM, Eclipse, Petrel, BOSIET, IWCF"
                }
            ]
            CvFieldMappingRepo.save_mappings(db, tid, mappings_1)
        else:
            mappings_2 = [
                {
                    "field_key": "fullName", "field_label_fa": "نام و نام خانوادگی", "category": "اطلاعات فردی",
                    "dom_selector": "input[name='fullName']", "field_type": "text",
                    "site_original_value": "رضا مرادی", "pdf_extracted_value": "Reza Moradi",
                    "pdf_confidence": 0.98, "pdf_evidence_quote": "Reza Moradi - Petrochemical Process Supervisor",
                    "comparison_state": "KEEP_SITE", "final_approved_value": "رضا مرادی"
                },
                {
                    "field_key": "degree", "field_label_fa": "آخرین مقطع تحصیلی", "category": "تحصیلات",
                    "dom_selector": "select[name='degree']", "field_type": "select",
                    "site_original_value": "کارشناسی شیمی کاربردی (Bachelor)", "pdf_extracted_value": "دکتری مهندسی شیمی (Ph.D.)",
                    "pdf_confidence": 0.97, "pdf_evidence_quote": "Ph.D. in Chemical Engineering, Amirkabir University of Technology (2018 - 2022)",
                    "comparison_state": "CONFLICT_DETECTED", "final_approved_value": None
                },
                {
                    "field_key": "experience", "field_label_fa": "سابقه کار (سال)", "category": "شغل و انتظارات",
                    "dom_selector": "input[name='experience']", "field_type": "number",
                    "site_original_value": "2", "pdf_extracted_value": "6",
                    "pdf_confidence": 0.94, "pdf_evidence_quote": "Work Experience (Total: 6 Years)",
                    "comparison_state": "CONFLICT_DETECTED", "final_approved_value": None
                },
                {
                    "field_key": "email", "field_label_fa": "پست الکترونیکی", "category": "اطلاعات تماس",
                    "dom_selector": "input[name='email']", "field_type": "text",
                    "site_original_value": "", "pdf_extracted_value": "reza.moradi.test@example.com",
                    "pdf_confidence": 0.99, "pdf_evidence_quote": "Email: reza.moradi.test@example.com",
                    "comparison_state": "AUTO_FILLED_FROM_PDF", "final_approved_value": "reza.moradi.test@example.com"
                },
                {
                    "field_key": "current_position", "field_label_fa": "عنوان شغلی فعلی", "category": "شغل و انتظارات",
                    "dom_selector": "input[name='currentJob']", "field_type": "text",
                    "site_original_value": "کارشناس فرآیند", "pdf_extracted_value": "سرپرست فرآیند مجتمع پتروشیمی",
                    "pdf_confidence": 0.92, "pdf_evidence_quote": "Process Lead at Asaluyeh Petrochemical Complex (2020 - Present, 4 Years)",
                    "comparison_state": "AUTO_FILLED_FROM_PDF", "final_approved_value": "سرپرست فرآیند مجتمع پتروشیمی"
                }
            ]
            CvFieldMappingRepo.save_mappings(db, tid, mappings_2)

    return {
        "success": True,
        "seeded_toy_ids": toy_ids,
        "message": "۲ رزومه تستی اسباب‌بازی و مقادیر نگاشت هوشمند با موفقیت تولید و در ساندباکس ثبت شدند."
    }

@app.get("/api/sync/portal-stats")
def get_portal_stats():
    try:
        from backend.rpa.crawler import CvCrawler
        stats = CvCrawler.get_portal_statistics()
        return {"success": True, "stats": stats}
    except Exception as e:
        return {"success": False, "error": str(e), "stats": {}}

@app.post("/api/sync/unreviewed")
def sync_unreviewed_resumes(limit: int = 25, status: Optional[str] = "AUTO", db: Session = Depends(get_db)):
    try:
        SystemLogger.info(f"شروع درخواست همگام‌سازی زنده برای حداکثر {limit} رزومه (فیلتر وضعیت: {status})...", module="API")
        from backend.rpa.crawler import CvCrawler
        result = CvCrawler.sync_unreviewed_resumes(limit=limit, status_filter=status)
        SystemLogger.success(f"همگام‌سازی پایان یافت: {result['message']}", module="API")
        return result
    except PermissionError as e:
        SystemLogger.error(f"خطای دسترسی در ورود به پنل سایت: {e}", module="API", exc=e)
        raise HTTPException(status_code=401, detail=str(e))
    except Exception as e:
        SystemLogger.error(f"خطای سرور در همگام‌سازی زنده: {e}", module="API", exc=e)
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/cvs/{cv_id}/analyze")
def analyze_single_cv(cv_id: str, db: Session = Depends(get_db)):
    from backend.worker.ai_queue_worker import AiQueueWorker
    try:
        SystemLogger.info(f"درخواست پردازش و تحلیل مجدد هوش مصنوعی برای رزومه #{cv_id}", module="API")
        result = AiQueueWorker.process_single_cv(cv_id)
        return {"success": True, "data": result}
    except Exception as e:
        SystemLogger.error(f"خطا در تحلیل هوش مصنوعی رزومه #{cv_id}: {e}", module="API", exc=e)
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/ai/queue/status")
def get_ai_queue_status():
    from backend.worker.ai_queue_worker import AiQueueWorker
    return AiQueueWorker.get_status_info()

@app.post("/api/ai/queue/start")
def start_ai_queue():
    from backend.worker.ai_queue_worker import AiQueueWorker
    AiQueueWorker.get_instance().resume()
    return {"success": True, "message": "صف پردازش هوش مصنوعی با موفقیت فعال شد."}

@app.post("/api/ai/queue/pause")
def pause_ai_queue():
    from backend.worker.ai_queue_worker import AiQueueWorker
    AiQueueWorker.get_instance().pause()
    return {"success": True, "message": "صف پردازش هوش مصنوعی موقتاً متوقف شد."}

@app.get("/api/logs")
def get_system_logs(limit: int = 50, level: Optional[str] = None):
    return SystemLogger.get_recent_logs(limit=limit, level=level)

@app.post("/api/config")
def update_config(req: ConfigUpdateRequest, db: Session = Depends(get_db)):
    if req.sandbox_mode is not None:
        SystemConfigRepo.set_value(db, "sandbox_mode", "true" if req.sandbox_mode else "false")
    if req.write_dry_run is not None:
        SystemConfigRepo.set_value(db, "write_dry_run", "true" if req.write_dry_run else "false")
    if req.llm_provider:
        if req.llm_provider not in ("local", "antigravity_cli", "openai_api"):
            raise HTTPException(status_code=400, detail="llm_provider باید یکی از مقادیر local, antigravity_cli یا openai_api باشد.")
        SystemConfigRepo.set_value(db, "llm_provider", req.llm_provider)
    if req.ai_model_name:
        SystemConfigRepo.set_value(db, "ai_model_name", req.ai_model_name)
    if req.ai_endpoint is not None:
        SystemConfigRepo.set_value(db, "ai_endpoint", req.ai_endpoint)
    if req.ai_api_key is not None:
        SystemConfigRepo.set_value(db, "ai_api_key", req.ai_api_key)
    if req.antigravity_cli_cmd:
        SystemConfigRepo.set_value(db, "antigravity_cli_cmd", req.antigravity_cli_cmd)
    if req.ai_timeout_seconds is not None:
        SystemConfigRepo.set_value(db, "ai_timeout_seconds", str(max(30, req.ai_timeout_seconds)))
    if req.use_vision is not None:
        SystemConfigRepo.set_value(db, "ai_use_vision", "true" if req.use_vision else "false")
    return {"success": True, "message": "تنظیمات سامانه با موفقیت به‌روزرسانی شد."}

@app.get("/api/audit")
def list_audit_logs(limit: int = 50, db: Session = Depends(get_db)):
    logs = db.query(AuditLog).order_by(AuditLog.log_id.desc()).limit(limit).all()
    return [
        {
            "log_id": l.log_id,
            "cv_id": l.cv_id,
            "action_type": l.action_type,
            "status": l.status,
            "details": json.loads(l.details_json) if l.details_json else None,
            "created_at": l.created_at.isoformat() if l.created_at else None
        }
        for l in logs
    ]

# --- Modern Frontend Dashboard ---
@app.get("/", response_class=HTMLResponse)
def get_dashboard():
    dashboard_html_path = ROOT_DIR / "frontend" / "index.html"
    if dashboard_html_path.exists():
        with open(dashboard_html_path, "r", encoding="utf-8") as f:
            return f.read()
    return "<h1>IranOilJob CV Copilot Server Running</h1>"
