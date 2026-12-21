"""
Single Source of Truth (SSOT) Pydantic v2 schemas and enums for IranOilJob CV Copilot v2.1 (Production 1).

Fixes Audit Bugs:
- #4: Official 6-value SiteResumeStatus enum (60, 30, 40, 50, 10, 20).
- #8: Unified CanonicalResume schema with real `None` (never Persian placeholder strings).
- #19: Dynamic age field (computed from ISO birthdate via date.today()).

Also enforces:
- All 19 v2.1 AppSubStatus tags mapped to the 6 official site statuses.
- Non-destructive preservation of secondOccupationId, secondOccupationTitle,
  secondJobPositionTypeRefId, and secondJobPositionTypeRefTitle across read/snapshot/write.
- Exact HAR write contracts (PUT /Resume, PUT /JobSeeker, PUT /contactAccount,
  POST /JobExperience, POST /EducationalRecord, POST /CourseDocument).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum, IntEnum
from typing import Any, Dict, List, Literal, Optional, Set
from pydantic import BaseModel, ConfigDict, Field


# ==============================================================================
# 1. Official Site Statuses, App Sub-Statuses & Internal Pipeline Enums
# ==============================================================================
class SiteResumeStatus(IntEnum):
    """Exact 6 official resume statuses on iranoiljob.com admin panel (Audit Bug #4 fix)."""

    ADMIN_APPROVED = 10
    ADMIN_REJECTED = 20
    AWAITING_USER_ANSWER = 30
    AWAITING_CONFIRMATION = 40
    AWAITING_FINAL_CONFIRMATION = 50
    NOT_REVIEWED = 60


SITE_STATUS_LABELS_FA: Dict[int, str] = {
    SiteResumeStatus.NOT_REVIEWED: "بررسی نشده",
    SiteResumeStatus.AWAITING_USER_ANSWER: "در انتظار پاسخ کاربر",
    SiteResumeStatus.AWAITING_CONFIRMATION: "در انتظار تایید",
    SiteResumeStatus.AWAITING_FINAL_CONFIRMATION: "در انتظار تایید نهایی",
    SiteResumeStatus.ADMIN_APPROVED: "تایید شده",
    SiteResumeStatus.ADMIN_REJECTED: "رد شده",
}


class AppSubStatus(str, Enum):
    """All 19 v2.1 internal app sub-statuses mapped onto the 6 fixed site statuses."""

    # 60 - بررسی نشده
    QUEUE_PENDING_AI = "queue_pending_ai"

    # 30 - در انتظار پاسخ کاربر
    EMPTY_PROFILE_NUDGE = "empty_profile_nudge"
    MISSING_MANDATORY_FIELDS = "missing_mandatory_fields"
    INCOMPLETE_HISTORY_OR_EDU = "incomplete_history_or_edu"
    RIG_LADDER_INCOMPLETE = "rig_ladder_incomplete"

    # 40 - در انتظار تایید
    HITL_RED_FLAG = "hitl_red_flag"
    HITL_UNREADABLE_PDF = "hitl_unreadable_pdf"
    HITL_SUGGESTED_REJECT = "hitl_suggested_reject"
    ROLLBACK_REQUESTED = "rollback_requested"

    # 50 - در انتظار تایید نهایی
    AI_MAJOR_EDIT_QA = "ai_major_edit_qa"
    SUPERVISOR_REVIEW = "supervisor_review"

    # 10 - تایید شده
    AI_AUTO_APPROVED = "ai_auto_approved"
    AI_ENRICHED_MINOR = "ai_enriched_minor"
    AI_ENRICHED_MAJOR = "ai_enriched_major"
    APPROVED_MISSING_SKILLS = "approved_missing_skills"
    APPROVED_PHOTO_REMOVED = "approved_photo_removed"

    # 20 - رد شده
    HARD_REJECT_CONFIRMED = "hard_reject_confirmed"
    AUTO_EXPIRED_45D = "auto_expired_45d"
    NON_OIL_HOMONYM_REJECT = "non_oil_homonym_reject"


SUB_STATUS_TO_SITE_STATUS: Dict[AppSubStatus, SiteResumeStatus] = {
    AppSubStatus.QUEUE_PENDING_AI: SiteResumeStatus.NOT_REVIEWED,
    AppSubStatus.EMPTY_PROFILE_NUDGE: SiteResumeStatus.AWAITING_USER_ANSWER,
    AppSubStatus.MISSING_MANDATORY_FIELDS: SiteResumeStatus.AWAITING_USER_ANSWER,
    AppSubStatus.INCOMPLETE_HISTORY_OR_EDU: SiteResumeStatus.AWAITING_USER_ANSWER,
    AppSubStatus.RIG_LADDER_INCOMPLETE: SiteResumeStatus.AWAITING_USER_ANSWER,
    AppSubStatus.HITL_RED_FLAG: SiteResumeStatus.AWAITING_CONFIRMATION,
    AppSubStatus.HITL_UNREADABLE_PDF: SiteResumeStatus.AWAITING_CONFIRMATION,
    AppSubStatus.HITL_SUGGESTED_REJECT: SiteResumeStatus.AWAITING_CONFIRMATION,
    AppSubStatus.ROLLBACK_REQUESTED: SiteResumeStatus.AWAITING_CONFIRMATION,
    AppSubStatus.AI_MAJOR_EDIT_QA: SiteResumeStatus.AWAITING_FINAL_CONFIRMATION,
    AppSubStatus.SUPERVISOR_REVIEW: SiteResumeStatus.AWAITING_FINAL_CONFIRMATION,
    AppSubStatus.AI_AUTO_APPROVED: SiteResumeStatus.ADMIN_APPROVED,
    AppSubStatus.AI_ENRICHED_MINOR: SiteResumeStatus.ADMIN_APPROVED,
    AppSubStatus.AI_ENRICHED_MAJOR: SiteResumeStatus.ADMIN_APPROVED,
    AppSubStatus.APPROVED_MISSING_SKILLS: SiteResumeStatus.ADMIN_APPROVED,
    AppSubStatus.APPROVED_PHOTO_REMOVED: SiteResumeStatus.ADMIN_APPROVED,
    AppSubStatus.HARD_REJECT_CONFIRMED: SiteResumeStatus.ADMIN_REJECTED,
    AppSubStatus.AUTO_EXPIRED_45D: SiteResumeStatus.ADMIN_REJECTED,
    AppSubStatus.NON_OIL_HOMONYM_REJECT: SiteResumeStatus.ADMIN_REJECTED,
}


class LocalPipelineStatus(str, Enum):
    """Local processing state machine strictly decoupled from `site_status`."""

    NEW = "NEW"
    SYNCED = "SYNCED"
    AI_QUEUED = "AI_QUEUED"
    AI_PROCESSING = "AI_PROCESSING"
    AI_FAILED = "AI_FAILED"
    AWAITING_OPERATOR_REVIEW = "AWAITING_OPERATOR_REVIEW"
    APPROVED_BY_OPERATOR = "APPROVED_BY_OPERATOR"
    WRITING_TO_SITE = "WRITING_TO_SITE"
    COMPLETED = "COMPLETED"
    ROLLED_BACK = "ROLLED_BACK"
    REJECTED_FOR_REVIEW = "REJECTED_FOR_REVIEW"


PROTECTED_PIPELINE_STATUSES: Set[str] = {
    LocalPipelineStatus.AI_PROCESSING.value,
    LocalPipelineStatus.AWAITING_OPERATOR_REVIEW.value,
    LocalPipelineStatus.APPROVED_BY_OPERATOR.value,
    LocalPipelineStatus.WRITING_TO_SITE.value,
    LocalPipelineStatus.COMPLETED.value,
}


class SnapshotLifecycleStatus(str, Enum):
    """90-day snapshot lifecycle state machine."""

    ACTIVE_BACKUP = "ACTIVE_BACKUP"
    USER_CONFIRMED_PENDING_DELETE = "USER_CONFIRMED_PENDING_DELETE"
    PURGED = "PURGED"
    USER_REJECTED_ROLLED_BACK = "USER_REJECTED_ROLLED_BACK"
    FINALIZED_ON_SITE = "FINALIZED_ON_SITE"


# ==============================================================================
# 2. Verified Site Lookup Constants (HAR Contract G02_03)
# ==============================================================================
JOB_POSITION_TYPE_LABELS_FA: Dict[int, str] = {
    45: "کارشناس",
    46: "تکنسین",
    47: "رئیس",
    48: "سرپرست",
    49: "کارآموز",
    50: "کارشناس ارشد",
    51: "اپراتور",
    52: "سوپروایزر",
    53: "مدیر",
    54: "کارگر",
    55: "فارغ التحصیل",
}

EDUCATION_LEVEL_LABELS_FA: Dict[int, str] = {
    0: "عمومی",
    40: "دیپلم",
    50: "کارشناسی",
    60: "کارشناسی ارشد",
    70: "دکترا",
    80: "کاردانی / فوق دیپلم",
}

CONTACT_REFERENCE_TYPE_JOBSEEKER: int = 20
CONTACT_ACCOUNT_TYPE_EMAIL: int = 60
CONTACT_ACCOUNT_TYPE_MOBILE: int = 80
CONTACT_ACCOUNT_TYPE_EMERGENCY: int = 90


# ==============================================================================
# 3. Canonical Resume Read Schema (Real `None`, Zero Persian Placeholders)
# ==============================================================================
class MetaSection(BaseModel):
    model_config = ConfigDict(extra="allow")

    resume_id: int
    job_seeker_id: Optional[int] = None
    user_id: Optional[str] = None
    site_status: Optional[int] = None
    site_status_label: Optional[str] = None
    date_created: Optional[str] = None
    date_modified: Optional[str] = None
    is_admin_approved: Optional[bool] = None
    admin_approval_description: Optional[str] = None
    reject_reason: Optional[str] = None
    is_bookmarked: Optional[bool] = None
    can_view_resume: Optional[bool] = None
    message_sent: Optional[bool] = None


class IdentitySection(BaseModel):
    model_config = ConfigDict(extra="allow")

    first_name: Optional[str] = None
    last_name: Optional[str] = None
    full_name: Optional[str] = None
    english_name: Optional[str] = None
    birthdate: Optional[str] = None
    computed_age: Optional[int] = None
    gender: Optional[int] = None
    marital_status: Optional[int] = None
    marital_status_string: Optional[str] = None
    military_service_status: Optional[int] = None
    military_service_status_string: Optional[str] = None
    national_code: Optional[str] = None
    country_id: Optional[int] = None
    state_id: Optional[int] = None
    state_title: Optional[str] = None
    city_id: Optional[int] = None
    city_title: Optional[str] = None
    can_work_outside_home_town: Optional[bool] = None
    profile_image_url: Optional[str] = None
    linkedin_address: Optional[str] = None
    job_seeker_status: Optional[int] = None


class ContactSection(BaseModel):
    model_config = ConfigDict(extra="allow")

    mobile: Optional[str] = None
    email: Optional[str] = None
    mobile_contact_id: Optional[int] = None
    email_contact_id: Optional[int] = None
    emergency_phone: Optional[str] = None
    emergency_contact_id: Optional[int] = None


class CareerSection(BaseModel):
    """
    Preserves both primary and secondary occupations non-destructively.
    `requested_wage` is strictly preserved untouched (outside AI approval gate).
    """

    model_config = ConfigDict(extra="allow")

    title: Optional[str] = None
    occupation_id: Optional[int] = None
    occupation_title: Optional[str] = None
    second_occupation_id: Optional[int] = None
    second_occupation_title: Optional[str] = None
    job_position_type_ref_id: Optional[int] = None
    job_position_type_ref_title: Optional[str] = None
    second_job_position_type_ref_id: Optional[int] = None
    second_job_position_type_ref_title: Optional[str] = None
    domain_activity: Optional[str] = None
    is_oil_tag: bool = False
    is_intern: bool = False
    last_wage: Optional[float] = None
    requested_wage: Optional[float] = None
    job_experience_year: Optional[float] = None
    sum_of_experience_year: Optional[float] = None


class DescriptionsSection(BaseModel):
    model_config = ConfigDict(extra="allow")

    resume_description: Optional[str] = None
    second_description: Optional[str] = None
    job_seeker_description_html: Optional[str] = None
    other_description: Optional[str] = None


class EducationalRecordItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: Optional[int] = None
    resume_id: Optional[int] = None
    university_ref_id: Optional[int] = None
    university_title: Optional[str] = None
    education_location: Optional[str] = None
    grade: Optional[float] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    education_level: Optional[int] = None
    education_level_label: Optional[str] = None
    university_level: Optional[int] = None
    university_level_label: Optional[str] = None
    majorsref_id: Optional[int] = None
    majorsref_title: Optional[str] = None
    description: Optional[str] = None
    is_below_diploma: Optional[bool] = None
    total_year: Optional[float] = None
    is_studying: Optional[bool] = None
    is_dropout: Optional[bool] = None


class JobExperienceItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: Optional[int] = None
    resume_id: Optional[int] = None
    title: Optional[str] = None
    job_position_type_ref_id: Optional[int] = None
    job_position_type_ref_title: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    field_of_activity: Optional[Any] = None
    manager: Optional[str] = None
    description: Optional[str] = None
    reason_to_leave: Optional[str] = None
    location: Optional[str] = None
    is_working: Optional[bool] = None
    state_id: Optional[int] = None
    state_title: Optional[str] = None
    total_year: Optional[float] = None
    last_wage: Optional[float] = None


class SkillItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: Optional[int] = None
    skill_ref_id: Optional[int] = None
    title: Optional[str] = None
    category_id: Optional[int] = None
    category_title: Optional[str] = None
    description: Optional[str] = None
    is_soft_skill: Optional[bool] = None
    proficiency_level: Optional[int] = None
    mastery_level: Optional[int] = None


class LanguageSkillItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: Optional[int] = None
    title: Optional[str] = None
    level: Optional[Any] = None


class CourseDocumentItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: Optional[int] = None
    job_seeker_id: Optional[int] = None
    title: Optional[str] = None
    issue_year: Optional[str] = None
    organization: Optional[str] = None
    description: Optional[str] = None
    is_official: Optional[bool] = None


class AttachmentItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: Optional[int] = None
    resume_id: Optional[int] = None
    original_file_name: Optional[str] = None
    generated_file_name: Optional[str] = None
    size_in_byte: Optional[int] = None
    type: Optional[int] = None
    date_created: Optional[str] = None


class StatusLogItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    resume_id: Optional[int] = None
    user_full_name: Optional[str] = None
    user_id: Optional[str] = None
    date_time: Optional[str] = None
    old_status: Optional[int] = None
    new_status: Optional[int] = None


class CanonicalResume(BaseModel):
    """Complete canonical representation of a resume built from the 6 GET endpoints."""

    model_config = ConfigDict(extra="allow")

    meta: MetaSection
    identity: IdentitySection = Field(default_factory=IdentitySection)
    contact: ContactSection = Field(default_factory=ContactSection)
    career: CareerSection = Field(default_factory=CareerSection)
    descriptions: DescriptionsSection = Field(default_factory=DescriptionsSection)
    educational_records: List[EducationalRecordItem] = Field(default_factory=list)
    job_experiences: List[JobExperienceItem] = Field(default_factory=list)
    skills: List[SkillItem] = Field(default_factory=list)
    language_skills: List[LanguageSkillItem] = Field(default_factory=list)
    course_documents: List[CourseDocumentItem] = Field(default_factory=list)
    certificates: List[Dict[str, Any]] = Field(default_factory=list)
    honors: List[Dict[str, Any]] = Field(default_factory=list)
    attachments: List[AttachmentItem] = Field(default_factory=list)
    status_logs: List[StatusLogItem] = Field(default_factory=list)


# ==============================================================================
# 4. AI Extraction, v2.1 Modules & Policy RAG Schemas
# ==============================================================================
class ExtractedFieldValue(BaseModel):
    model_config = ConfigDict(extra="allow")

    value: Any = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    evidence: Optional[str] = None


class AiExtractionResult(BaseModel):
    """Strict structured output returned by LLM (zero fake 0.95 fallback)."""

    model_config = ConfigDict(extra="allow")

    extracted_fields: Dict[str, ExtractedFieldValue] = Field(default_factory=dict)
    extracted_educations: List[Dict[str, Any]] = Field(default_factory=list)
    extracted_experiences: List[Dict[str, Any]] = Field(default_factory=list)
    extracted_skills: List[str] = Field(default_factory=list)
    extracted_courses: List[Dict[str, Any]] = Field(default_factory=list)
    generated_biography_html: Optional[str] = None
    detected_language: Optional[str] = None
    overall_confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    applied_policy_ids: List[str] = Field(default_factory=list)
    token_usage: Dict[str, Any] = Field(default_factory=dict)
    provider: Optional[str] = None
    model_name: Optional[str] = None


class AttachmentGuardResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    is_valid_resume: bool
    attachment_kind: Literal[
        "valid_resume_pdf",
        "scanned_resume_pdf",
        "personal_photo",
        "insurance_or_unrelated_screenshot",
        "corrupt_or_unreadable",
        "incomplete_attachment",
        "missing_attachment",
    ]
    completeness_score: float = Field(default=0.0, ge=0.0, le=1.0)
    page_count: int = 0
    requires_vision: bool = False
    reason_fa: str = ""
    warnings: List[str] = Field(default_factory=list)


class PhotoModerationResult(BaseModel):
    """Decoupled Vision Moderation Gate result (strictly 2 decisions: approve | remove)."""

    model_config = ConfigDict(extra="allow")

    has_photo: bool = False
    profile_image_url: Optional[str] = None
    decision: Literal["approve", "remove"] = "approve"
    reason_fa: str = ""
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    queued_for_manual_action: bool = False
    archived_snapshot_path: Optional[str] = None


class SanitizationChange(BaseModel):
    field_path: str
    removed_phrases: List[str] = Field(default_factory=list)
    original_excerpt: str = ""
    cleaned_excerpt: str = ""


class SanitizationResult(BaseModel):
    was_modified: bool = False
    cleaned_fields: Dict[str, Optional[str]] = Field(default_factory=dict)
    changes: List[SanitizationChange] = Field(default_factory=list)


class PolicyCardScope(str, Enum):
    GLOBAL = "GLOBAL"
    CONDITIONAL = "CONDITIONAL"


class PolicyCardStatus(str, Enum):
    ACTIVE = "active"
    DEPRECATED = "deprecated"


class PolicyCardSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    rule_id: str
    scope: PolicyCardScope
    title: str = ""
    triggers: List[str] = Field(default_factory=list)
    rule_text: str
    examples: List[str] = Field(default_factory=list)
    status: PolicyCardStatus = PolicyCardStatus.ACTIVE
    version: int = 1
    updated_by: str = "system_seed"
    updated_at: Optional[str] = None


class PolicyDiffPreview(BaseModel):
    operation: Literal["CREATE", "UPDATE", "DELETE"]
    rule_id: str
    old_card: Optional[PolicyCardSchema] = None
    new_card: Optional[PolicyCardSchema] = None
    conflicting_rule_ids: List[str] = Field(default_factory=list)
    conflict_notes: List[str] = Field(default_factory=list)


class RuleCheckItem(BaseModel):
    code: str
    status: Literal["PASS", "WARN", "FAIL"]
    message_fa: str
    policy_id: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)


class RulesEvaluationReport(BaseModel):
    model_config = ConfigDict(extra="allow")

    checks: List[RuleCheckItem] = Field(default_factory=list)
    bounce_count: int = 0
    missing_mandatory_sections: List[str] = Field(default_factory=list)
    suggested_site_status: SiteResumeStatus = SiteResumeStatus.AWAITING_CONFIRMATION
    suggested_sub_status: AppSubStatus = AppSubStatus.HITL_RED_FLAG
    suggested_operator_note: str = ""
    is_oil_tag_recommendation: Optional[bool] = None
    is_oil_tag_reason_fa: Optional[str] = None
    manual_actions_required: List[Dict[str, Any]] = Field(default_factory=list)
    pilot_mode_intercepted: bool = False
    applied_policy_ids: List[str] = Field(default_factory=list)


# ==============================================================================
# 5. Exact HAR Write Payloads (Contract G02_03)
# ==============================================================================
class PutResumePayload(BaseModel):
    """
    Exact contract for `PUT /api/fa/Resume`.
    - `resumeId` MUST be string.
    - `secondOccupationId`, `secondOccupationTitle`, `secondJobPositionTypeRefId`,
      and `secondJobPositionTypeRefTitle` are ALWAYS passed through from existing data.
    """

    resumeId: str
    title: Optional[str] = None
    lastWage: Optional[float] = 0
    requestedWage: Optional[float] = 0
    jobSeekerStatus: Optional[int] = None
    occupationId: Optional[int] = None
    occupationTitle: Optional[str] = None
    secondOccupationId: Optional[int] = None
    secondOccupationTitle: Optional[str] = None
    jobPositionTypeRefId: Optional[int] = None
    secondJobPositionTypeRefId: Optional[int] = None
    secondJobPositionTypeRefTitle: Optional[str] = None
    cityId: Optional[int] = None
    stateId: Optional[int] = None
    domainActivity: Optional[str] = None
    isOilTag: bool = False
    canWorkOutsideHomeTown: Optional[bool] = None


class PutJobSeekerPayload(BaseModel):
    """Exact contract for `PUT /api/fa/JobSeeker`."""

    id: int
    firstName: Optional[str] = None
    lastName: Optional[str] = None
    englishName: Optional[str] = None
    birthdate: Optional[str] = None
    nationalCode: Optional[str] = None
    militaryServiceStatus: Optional[int] = None
    sumOfExperienceYear: Optional[int] = 0
    linkedinAddress: Optional[str] = None
    domainActivity: Optional[str] = None
    gender: Optional[int] = None
    maritalStatus: Optional[int] = None
    email: Optional[str] = None
    profileImageUrl: Optional[str] = None
    description: Optional[str] = None
    cityId: Optional[int] = None
    stateId: Optional[int] = None
    jobPositionTypeRefId: Optional[int] = None
    occupationTitle: Optional[str] = None
    userId: Optional[str] = None
    isOilTag: bool = False


class ContactAccountWriteItem(BaseModel):
    id: int
    type: int  # 60 = email, 80 = mobile
    value: Optional[str] = None
    referenceId: int


class PutContactAccountPayload(BaseModel):
    """Exact contract for `PUT /api/fa/contactAccount`."""

    referenceType: int = CONTACT_REFERENCE_TYPE_JOBSEEKER
    contactAccounts: List[ContactAccountWriteItem] = Field(default_factory=list)


class PostJobExperiencePayload(BaseModel):
    """Exact contract for `POST /api/fa/JobExperience` (`resumeId` & `fieldOfActivity` are strings)."""

    resumeId: str
    title: str
    jobPositionTypeRefId: Optional[int] = None
    startDate: Optional[str] = None
    endDate: Optional[str] = None
    fieldOfActivity: str = "10"
    startDay: Optional[int] = None
    startMonth: Optional[int] = None
    startYear: Optional[int] = None
    endDay: Optional[int] = None
    endMonth: Optional[int] = None
    endYear: Optional[int] = None
    description: Optional[str] = None
    location: Optional[str] = None
    isWorking: bool = False


class PostEducationalRecordItem(BaseModel):
    """Exact contract item for `POST /api/fa/EducationalRecord` (note lowercase `r` in majorsrefId/Title)."""

    id: int = 0
    title: Optional[str] = None
    grade: Optional[float] = 0
    startDay: Optional[int] = None
    startMonth: Optional[int] = None
    startYear: Optional[int] = None
    endDay: Optional[int] = None
    endMonth: Optional[int] = None
    endYear: Optional[int] = None
    educationLevel: Optional[int] = None
    universityLevel: Optional[int] = None
    universityRefId: Optional[int] = None
    universityRefTitle: Optional[str] = None
    majorsrefId: Optional[int] = None
    description: Optional[str] = None
    majorsrefTitle: Optional[str] = None
    startDate: Optional[str] = None
    endDate: Optional[str] = None


class PostEducationalRecordPayload(BaseModel):
    """Exact contract for `POST /api/fa/EducationalRecord` (`resumeId` is int)."""

    educationalRecords: List[PostEducationalRecordItem] = Field(default_factory=list)
    resumeId: int


class PostCourseDocumentItem(BaseModel):
    title: str
    issueYear: Optional[str] = None
    organization: Optional[str] = None
    description: Optional[str] = None


class PostCourseDocumentPayload(BaseModel):
    """Exact contract for `POST /api/fa/CourseDocument`."""

    jobSeekerId: int
    courseDocuments: List[PostCourseDocumentItem] = Field(default_factory=list)
