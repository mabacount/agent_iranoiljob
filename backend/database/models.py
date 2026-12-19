"""
SQLAlchemy ORM models for IranOilJob CV Copilot v2.1 (Production 1).

Fixes Audit Bugs #3, #4, #14, #16 and adds full v2.1 persistence:
- Decoupled `site_status` (6 official codes) vs `local_pipeline_status` vs `app_sub_status` (19 tags).
- Non-destructive storage of both primary and secondary occupations (`second_occupation_id`,
  `second_occupation_title`, `second_job_position_type_ref_id`).
- `ResumeSnapshot`: 90-day pre-edit & pre-sync snapshots + removed profile photo archive.
- `SmsDeliveryLog`: Faraz SMS v1 request + raw JSON response audit trail (Dry-Run & live).
- `PolicyCard` & `PolicyCardVersion`: Dynamic Policy RAG atomic cards with full versioning.
- `ManualActionQueue`: Safe operator action queue for HAR feature-flagged operations
  (profile photo deletion & isOilTag toggling).
- 45-day empty/incomplete profile TTL and offshore SMS nudge tracking.
"""

from __future__ import annotations

from datetime import datetime
from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


class SystemConfig(Base):
    __tablename__ = "system_config"

    key = Column(String(100), primary_key=True)
    value = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CvRecord(Base):
    __tablename__ = "cv_records"

    cv_id = Column(String(50), primary_key=True)  # e.g., "128298"
    job_seeker_id = Column(Integer, nullable=True, index=True)
    source_url = Column(Text, nullable=False)
    applicant_name = Column(String(255), nullable=True)
    is_test_sandbox = Column(Boolean, default=False)

    # Attachment & PDF tracking
    file_path = Column(Text, nullable=True)
    file_extension = Column(String(20), nullable=True)
    is_valid_pdf = Column(Boolean, default=False)
    has_personal_cv = Column(Boolean, default=False)
    personal_pdf_path = Column(Text, nullable=True)
    oiljob_pdf_path = Column(Text, nullable=True)
    personal_filename = Column(String(255), nullable=True)

    # Decoupled Statuses (Audit Bugs #4 & #16)
    site_status = Column(Integer, nullable=False, default=60, index=True)
    local_pipeline_status = Column(String(50), nullable=False, default="SYNCED", index=True)
    # Legacy alias kept in sync for backward compatibility
    pipeline_status = Column(String(50), nullable=False, default="SYNCED")
    app_sub_status = Column(String(60), nullable=False, default="queue_pending_ai", index=True)

    # Occupations (Both Primary & Secondary preserved non-destructively)
    occupation_id = Column(Integer, nullable=True)
    occupation_title = Column(String(255), nullable=True)
    second_occupation_id = Column(Integer, nullable=True)
    second_occupation_title = Column(String(255), nullable=True)
    second_job_position_type_ref_id = Column(Integer, nullable=True)

    # HAR-verified flags & profile photo
    is_oil_tag = Column(Boolean, default=False)
    profile_image_url = Column(Text, nullable=True)

    # Canonical & Raw Site Data + AI / Rules / HITL Payloads
    canonical_json = Column(Text, nullable=True)
    raw_site_bundle_json = Column(Text, nullable=True)
    ai_extraction_json = Column(Text, nullable=True)
    rules_report_json = Column(Text, nullable=True)
    photo_moderation_json = Column(Text, nullable=True)
    sanitization_report_json = Column(Text, nullable=True)
    biography_draft_html = Column(Text, nullable=True)
    operator_approved_payload_json = Column(Text, nullable=True)
    operator_approved_at = Column(DateTime, nullable=True)

    # 45-Day Empty/Incomplete Profile TTL & Offshore Nudge Schedule (days 0, 7, 21, 38)
    awaiting_user_since = Column(DateTime, nullable=True)
    nudge_days_sent_json = Column(Text, nullable=False, default="[]")
    missing_sections_json = Column(Text, nullable=False, default="[]")

    # Metrics & Error Diagnostics
    has_conflicts = Column(Boolean, default=False)
    auto_filled_count = Column(Integer, default=0)
    conflict_count = Column(Integer, default=0)
    error_message = Column(Text, nullable=True)
    last_error_message = Column(Text, nullable=True)

    discovered_at = Column(DateTime, default=datetime.utcnow)
    last_synced_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    backups = relationship("CvBackup", back_populates="cv_record", cascade="all, delete-orphan")
    field_mappings = relationship("CvFieldMapping", back_populates="cv_record", cascade="all, delete-orphan")
    snapshots = relationship("ResumeSnapshot", back_populates="cv_record", cascade="all, delete-orphan")
    manual_actions = relationship("ManualActionQueue", back_populates="cv_record", cascade="all, delete-orphan")


class CvBackup(Base):
    __tablename__ = "cv_backups"

    backup_id = Column(Integer, primary_key=True, autoincrement=True)
    cv_id = Column(String(50), ForeignKey("cv_records.cv_id"), nullable=False, index=True)
    backup_type = Column(String(50), nullable=False, default="PRE_ACTION_INITIAL")
    dom_snapshot_path = Column(Text, nullable=False)
    screenshot_path = Column(Text, nullable=False)
    form_state_json = Column(Text, nullable=False)
    state_sha256_hash = Column(String(64), nullable=False)
    is_verified = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    cv_record = relationship("CvRecord", back_populates="backups")


class ResumeSnapshot(Base):
    """90-day pre-sync, golden pre-write, and removed-photo snapshot archive."""

    __tablename__ = "resume_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    cv_id = Column(String(50), ForeignKey("cv_records.cv_id"), nullable=False, index=True)
    # PRE_SYNC | GOLDEN_PRE_WRITE | PHOTO_REMOVED_ARCHIVE
    snapshot_type = Column(String(40), nullable=False, default="PRE_SYNC", index=True)

    raw_site_bundle_json = Column(Text, nullable=True)
    canonical_json = Column(Text, nullable=True)
    applied_payloads_json = Column(Text, nullable=True)

    # Profile photo moderation archive (90-day retention)
    archived_photo_url = Column(Text, nullable=True)
    archived_photo_path = Column(Text, nullable=True)
    photo_removal_reason = Column(Text, nullable=True)

    # ACTIVE_BACKUP | USER_CONFIRMED_PENDING_DELETE | PURGED | USER_REJECTED_ROLLED_BACK | FINALIZED_ON_SITE
    lifecycle_status = Column(String(40), nullable=False, default="ACTIVE_BACKUP", index=True)
    applied_to_site_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True, index=True)

    # PENDING | CONFIRMED | REJECTED
    user_decision = Column(String(20), nullable=False, default="PENDING", index=True)
    user_decision_note = Column(Text, nullable=True)
    user_confirmed_at = Column(DateTime, nullable=True)
    scheduled_purge_at = Column(DateTime, nullable=True, index=True)

    warn_14d_sent_at = Column(DateTime, nullable=True)
    warn_7d_sent_at = Column(DateTime, nullable=True)
    review_queue_export_path = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)

    cv_record = relationship("CvRecord", back_populates="snapshots")


class CvFieldMapping(Base):
    __tablename__ = "cv_field_mappings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    cv_id = Column(String(50), ForeignKey("cv_records.cv_id"), nullable=False, index=True)
    field_key = Column(String(100), nullable=False)
    field_label_fa = Column(String(255), nullable=False)
    category = Column(String(100), nullable=True, default="عمومی")
    dom_selector = Column(Text, nullable=False)
    field_type = Column(String(50), nullable=False)

    site_original_value = Column(Text, nullable=True)
    pdf_extracted_value = Column(Text, nullable=True)
    pdf_confidence = Column(Float, default=0.0)
    pdf_evidence_quote = Column(Text, nullable=True)

    # KEEP_SITE | WAITING_AI | AUTO_FILLED_FROM_PDF | CONFLICT_DETECTED | RESOLVED_BY_OPERATOR | READ_ONLY_PASSTHROUGH
    comparison_state = Column(String(50), nullable=False, default="KEEP_SITE")
    final_approved_value = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    cv_record = relationship("CvRecord", back_populates="field_mappings")


class SmsDeliveryLog(Base):
    """Audit log for Faraz SMS / IranPayamak REST API v1 (stores raw JSON response)."""

    __tablename__ = "sms_delivery_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    cv_id = Column(String(50), nullable=True, index=True)
    # AWAITING_ANSWER | EMPTY_PROFILE_NUDGE | WARN_14D | WARN_7D | MAJOR_EDIT_NOTICE
    scenario = Column(String(50), nullable=False, index=True)
    nudge_day = Column(Integer, nullable=True)
    mobile = Column(String(30), nullable=False)
    is_dry_run = Column(Boolean, nullable=False, default=True)
    request_payload_json = Column(Text, nullable=True)
    http_status = Column(Integer, nullable=True)
    raw_response_json = Column(Text, nullable=True)
    extracted_tracking_id = Column(String(120), nullable=True)
    status = Column(String(40), nullable=False, default="DRY_RUN")
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class PolicyCard(Base):
    """Atomic Policy RAG card (GLOBAL or CONDITIONAL)."""

    __tablename__ = "policy_cards"

    rule_id = Column(String(40), primary_key=True)  # e.g., POL-GLB-01, POL-CND-10
    scope = Column(String(20), nullable=False, index=True)  # GLOBAL | CONDITIONAL
    title = Column(String(255), nullable=False, default="")
    triggers_json = Column(Text, nullable=False, default="[]")
    rule_text = Column(Text, nullable=False)
    examples_json = Column(Text, nullable=False, default="[]")
    status = Column(String(20), nullable=False, default="active", index=True)  # active | deprecated
    version = Column(Integer, nullable=False, default=1)
    updated_by = Column(String(100), nullable=False, default="system_seed")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    versions = relationship("PolicyCardVersion", back_populates="policy_card", cascade="all, delete-orphan")


class PolicyCardVersion(Base):
    """Immutable version history of Policy RAG cards."""

    __tablename__ = "policy_card_versions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    rule_id = Column(String(40), ForeignKey("policy_cards.rule_id"), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    operation = Column(String(20), nullable=False, default="CREATE")  # CREATE | UPDATE | DELETE
    snapshot_json = Column(Text, nullable=False)
    updated_by = Column(String(100), nullable=False, default="operator")
    created_at = Column(DateTime, default=datetime.utcnow)

    policy_card = relationship("PolicyCard", back_populates="versions")


class ManualActionQueue(Base):
    """
    Operator Manual Action Queue for HAR-unverified write actions behind Feature Flags
    (e.g., PHOTO_DELETE, OIL_TAG_TOGGLE, ROLLBACK_REVIEW).
    """

    __tablename__ = "manual_action_queue"

    id = Column(Integer, primary_key=True, autoincrement=True)
    cv_id = Column(String(50), ForeignKey("cv_records.cv_id"), nullable=False, index=True)
    # PHOTO_DELETE | OIL_TAG_TOGGLE | ROLLBACK_REVIEW
    action_type = Column(String(40), nullable=False, index=True)
    # PENDING | COMPLETED | DISMISSED
    status = Column(String(20), nullable=False, default="PENDING", index=True)
    current_value = Column(Text, nullable=True)
    recommended_value = Column(Text, nullable=True)
    reason_fa = Column(Text, nullable=True)
    policy_id = Column(String(40), nullable=True)
    payload_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)
    resolved_by = Column(String(100), nullable=True)

    cv_record = relationship("CvRecord", back_populates="manual_actions")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    log_id = Column(Integer, primary_key=True, autoincrement=True)
    cv_id = Column(String(50), nullable=True, index=True)
    action_type = Column(String(60), nullable=False)
    details_json = Column(Text, nullable=True)
    status = Column(String(50), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
