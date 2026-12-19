import json
from datetime import datetime
from typing import List, Optional, Dict, Any
from sqlalchemy.orm import Session
from backend.database.models import SystemConfig, CvRecord, CvBackup, CvFieldMapping, AuditLog

class SystemConfigRepo:
    @staticmethod
    def get_value(db: Session, key: str, default: Optional[str] = None) -> Optional[str]:
        cfg = db.query(SystemConfig).filter(SystemConfig.key == key).first()
        return cfg.value if cfg else default

    @staticmethod
    def set_value(db: Session, key: str, value: str) -> None:
        cfg = db.query(SystemConfig).filter(SystemConfig.key == key).first()
        if cfg:
            cfg.value = value
            cfg.updated_at = datetime.utcnow()
        else:
            cfg = SystemConfig(key=key, value=value)
            db.add(cfg)
        db.commit()

    @staticmethod
    def is_sandbox_mode(db: Session) -> bool:
        val = SystemConfigRepo.get_value(db, "sandbox_mode", "true")
        return str(val).lower() == "true"

    @staticmethod
    def get_allowed_sandbox_ids(db: Session) -> List[str]:
        val = SystemConfigRepo.get_value(db, "allowed_test_cv_ids", "[]")
        try:
            return json.loads(val)
        except Exception:
            return []

    @staticmethod
    def add_allowed_sandbox_id(db: Session, cv_id: str) -> List[str]:
        ids = set(SystemConfigRepo.get_allowed_sandbox_ids(db))
        ids.add(str(cv_id))
        id_list = sorted(list(ids))
        SystemConfigRepo.set_value(db, "allowed_test_cv_ids", json.dumps(id_list))
        return id_list

    @staticmethod
    def is_dry_run(db: Session) -> bool:
        val = SystemConfigRepo.get_value(db, "write_dry_run", "true")
        return str(val).lower() == "true"

class CvRecordRepo:
    @staticmethod
    def get(db: Session, cv_id: str) -> Optional[CvRecord]:
        return db.query(CvRecord).filter(CvRecord.cv_id == str(cv_id)).first()

    @staticmethod
    def upsert(db: Session, cv_id: str, source_url: str, **kwargs) -> CvRecord:
        rec = CvRecordRepo.get(db, cv_id)
        if not rec:
            rec = CvRecord(cv_id=str(cv_id), source_url=source_url, **kwargs)
            db.add(rec)
        else:
            for k, v in kwargs.items():
                if hasattr(rec, k):
                    setattr(rec, k, v)
            rec.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(rec)
        return rec

    @staticmethod
    def list_all(db: Session, limit: int = 100, offset: int = 0) -> List[CvRecord]:
        return db.query(CvRecord).order_by(CvRecord.discovered_at.desc()).offset(offset).limit(limit).all()

    @staticmethod
    def update_status(db: Session, cv_id: str, status: str, error_message: Optional[str] = None) -> None:
        rec = CvRecordRepo.get(db, cv_id)
        if rec:
            rec.pipeline_status = status
            if error_message is not None:
                rec.error_message = error_message
            rec.updated_at = datetime.utcnow()
            db.commit()

class CvBackupRepo:
    @staticmethod
    def create(db: Session, cv_id: str, dom_path: str, screenshot_path: str, form_state: Dict[str, Any], state_hash: str, backup_type: str = "PRE_ACTION_INITIAL") -> CvBackup:
        backup = CvBackup(
            cv_id=str(cv_id),
            backup_type=backup_type,
            dom_snapshot_path=dom_path,
            screenshot_path=screenshot_path,
            form_state_json=json.dumps(form_state, ensure_ascii=False),
            state_sha256_hash=state_hash,
            is_verified=True,
            created_at=datetime.utcnow()
        )
        db.add(backup)
        db.commit()
        db.refresh(backup)
        return backup

    @staticmethod
    def get_latest(db: Session, cv_id: str) -> Optional[CvBackup]:
        return db.query(CvBackup).filter(CvBackup.cv_id == str(cv_id)).order_by(CvBackup.backup_id.desc()).first()

    @staticmethod
    def has_verified_backup(db: Session, cv_id: str) -> bool:
        backup = CvBackupRepo.get_latest(db, cv_id)
        return backup is not None and backup.is_verified is True

class CvFieldMappingRepo:
    @staticmethod
    def save_mappings(db: Session, cv_id: str, mappings: List[Dict[str, Any]]) -> None:
        for m in mappings:
            existing = db.query(CvFieldMapping).filter(
                CvFieldMapping.cv_id == str(cv_id),
                CvFieldMapping.field_key == m["field_key"]
            ).first()
            if existing:
                for k, v in m.items():
                    if hasattr(existing, k):
                        setattr(existing, k, v)
                existing.updated_at = datetime.utcnow()
            else:
                mapping = CvFieldMapping(cv_id=str(cv_id), **m)
                db.add(mapping)
        db.commit()

    @staticmethod
    def get_by_cv_id(db: Session, cv_id: str) -> List[CvFieldMapping]:
        return db.query(CvFieldMapping).filter(CvFieldMapping.cv_id == str(cv_id)).all()

class AuditLogRepo:
    @staticmethod
    def log(db: Session, action_type: str, status: str, cv_id: Optional[str] = None, details: Optional[Dict[str, Any]] = None) -> AuditLog:
        item = AuditLog(
            cv_id=str(cv_id) if cv_id else None,
            action_type=action_type,
            status=status,
            details_json=json.dumps(details, ensure_ascii=False) if details else None,
            created_at=datetime.utcnow()
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        return item
