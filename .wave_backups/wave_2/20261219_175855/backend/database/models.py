from datetime import datetime
from sqlalchemy import Column, Integer, String, Boolean, DateTime, Float, ForeignKey, Text
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()

class SystemConfig(Base):
    __tablename__ = "system_config"

    key = Column(String(100), primary_key=True)
    value = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class CvRecord(Base):
    __tablename__ = "cv_records"

    cv_id = Column(String(50), primary_key=True)  # e.g., "127122"
    source_url = Column(Text, nullable=False)
    applicant_name = Column(String(255), nullable=True)
    is_test_sandbox = Column(Boolean, default=False)
    file_path = Column(Text, nullable=True)
    file_extension = Column(String(20), nullable=True)
    is_valid_pdf = Column(Boolean, default=False)
    has_personal_cv = Column(Boolean, default=False)
    personal_pdf_path = Column(Text, nullable=True)
    oiljob_pdf_path = Column(Text, nullable=True)
    personal_filename = Column(String(255), nullable=True)

    # Status: 'DISCOVERED', 'BACKED_UP', 'DOWNLOADED_WAITING_AI', 'AI_PROCESSING',
    # 'READY_FOR_REVIEW', 'FORMAT_ERROR', 'SYNCING_TO_SITE', 'COMPLETED', 'ROLLED_BACK'
    pipeline_status = Column(String(50), nullable=False, default="DISCOVERED")
    
    has_conflicts = Column(Boolean, default=False)
    auto_filled_count = Column(Integer, default=0)
    conflict_count = Column(Integer, default=0)
    error_message = Column(Text, nullable=True)
    discovered_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    backups = relationship("CvBackup", back_populates="cv_record", cascade="all, delete-orphan")
    field_mappings = relationship("CvFieldMapping", back_populates="cv_record", cascade="all, delete-orphan")

class CvBackup(Base):
    __tablename__ = "cv_backups"

    backup_id = Column(Integer, primary_key=True, autoincrement=True)
    cv_id = Column(String(50), ForeignKey("cv_records.cv_id"), nullable=False)
    backup_type = Column(String(50), nullable=False, default="PRE_ACTION_INITIAL")
    dom_snapshot_path = Column(Text, nullable=False)
    screenshot_path = Column(Text, nullable=False)
    form_state_json = Column(Text, nullable=False)
    state_sha256_hash = Column(String(64), nullable=False)
    is_verified = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    cv_record = relationship("CvRecord", back_populates="backups")

class CvFieldMapping(Base):
    __tablename__ = "cv_field_mappings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    cv_id = Column(String(50), ForeignKey("cv_records.cv_id"), nullable=False)
    field_key = Column(String(100), nullable=False)
    field_label_fa = Column(String(255), nullable=False)
    category = Column(String(100), nullable=True, default="عمومی")
    dom_selector = Column(Text, nullable=False)
    field_type = Column(String(50), nullable=False)  # text, select, textarea, date

    site_original_value = Column(Text, nullable=True)
    pdf_extracted_value = Column(Text, nullable=True)
    pdf_confidence = Column(Float, default=0.0)
    pdf_evidence_quote = Column(Text, nullable=True)

    # State: 'KEEP_SITE', 'AUTO_FILLED_FROM_PDF', 'CONFLICT_DETECTED', 'RESOLVED_BY_OPERATOR'
    comparison_state = Column(String(50), nullable=False, default="KEEP_SITE")
    final_approved_value = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    cv_record = relationship("CvRecord", back_populates="field_mappings")

class AuditLog(Base):
    __tablename__ = "audit_logs"

    log_id = Column(Integer, primary_key=True, autoincrement=True)
    cv_id = Column(String(50), nullable=True)
    action_type = Column(String(50), nullable=False)  # 'TOY_CV_CREATED', 'BACKUP_CREATED', 'WRITE_DRY_RUN', 'LIVE_WRITE', 'ROLLBACK'
    details_json = Column(Text, nullable=True)
    status = Column(String(50), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
