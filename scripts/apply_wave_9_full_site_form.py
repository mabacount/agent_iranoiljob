#!/usr/bin/env python3
"""
Wave 9 — Full Site-Parity Manual Form: Live Site Lookups (Autocomplete & Cascading Dropdowns) + Unlimited Multi-Row Builders
Target repo: agent_iranoiljob (v2.3 Operator Studio + Wave 7 Hotfix 1 + Wave 8)

Upgrades:
1. Live Site Lookup API Endpoints in `backend/main.py` (with fast in-memory caching):
   - GET /api/lookups/states
   - GET /api/lookups/cities?state_id=...
   - GET /api/lookups/job-positions
   - GET /api/lookups/education-levels
   - GET /api/lookups/occupations?q=...
   - GET /api/lookups/majors?q=...
   - GET /api/lookups/universities?q=...
2. Full Site-Parity Manual Form in `frontend/index.html`:
   - Live searchable dropdowns (real site ID + title) for:
     * Primary & Secondary Occupation (`Occupation`)
     * Primary & Secondary Job Position Level (`jobPositionTypeRef`)
     * Cascading State -> City (`state/GetAll` -> `City/getByStateId`)
     * Official Education Level `<select>` (40/80/50/60/70/0 — zero free-text typos!)
     * Live searchable Major (`MajorsRef`) & University (`UniversityRef`)
   - Unlimited Multi-Row Builders ("+ افزودن ردیف جدید") for:
     * Job Experiences (multiple rows per save)
     * Educational Records (multiple rows per save)
     * Course Documents (multiple rows per save)
   - Displays current skills from the site cleanly (ready for Wave 10 skill write endpoints).
"""

from __future__ import annotations

import pathlib
import sys


def patch_file(path: pathlib.Path, replacements: list[tuple[str, str]], label: str) -> None:
    text = path.read_text(encoding="utf-8")
    changed = 0
    for old, new in replacements:
        if new in text:
            continue
        if old not in text:
            raise RuntimeError(f"[{label}] Could not find expected block in {path}:\n{old[:260]}")
        text = text.replace(old, new, 1)
        changed += 1
    path.write_text(text, encoding="utf-8")
    print(f"OK [{label}] {path.name} ({changed} patch(es) applied)")


def main() -> None:
    repo_root = pathlib.Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else pathlib.Path.cwd().resolve()
    print(f"Applying Wave 9 (Full Site-Parity Manual Form & Live Lookups) to: {repo_root}")

    # ------------------------------------------------------------------
    # 1. backend/main.py — Live Cached Site Lookup Endpoints
    # ------------------------------------------------------------------
    main_path = repo_root / "backend" / "main.py"
    patch_file(
        main_path,
        [
            (
                "from backend.rpa.crawler import CvCrawler, PortalSyncManager",
                "from backend.rpa.api_client import IranOilJobApiClient\nfrom backend.rpa.crawler import CvCrawler, PortalSyncManager",
            ),
            (
                '''@app.post("/api/sync/cancel")
def cancel_async_portal_sync():
    return PortalSyncManager.get_instance().cancel_active_sync()''',
                '''@app.post("/api/sync/cancel")
def cancel_async_portal_sync():
    return PortalSyncManager.get_instance().cancel_active_sync()


# ==============================================================================
# Live Site Reference Lookups (States, Cities, Occupations, Positions, Majors, Universities)
# ==============================================================================
_LOOKUP_CACHE: Dict[str, Any] = {}


def _norm_lookup_items(raw_list: Any, limit: int = 50) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not isinstance(raw_list, list):
        return out
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        iid = item.get("id") if item.get("id") is not None else item.get("value")
        title = item.get("title") or item.get("name") or item.get("text") or ""
        title = str(title).strip()
        if iid is None or not title:
            continue
        out.append({"id": iid, "title": title})
        if len(out) >= limit:
            break
    return out


@app.get("/api/lookups/education-levels")
def lookup_education_levels():
    from backend.schemas.canonical import EDUCATION_LEVEL_LABELS_FA
    order = [40, 80, 50, 60, 70, 0]
    items = [{"id": code, "title": EDUCATION_LEVEL_LABELS_FA[code]} for code in order if code in EDUCATION_LEVEL_LABELS_FA]
    return {"items": items}


@app.get("/api/lookups/job-positions")
def lookup_job_positions():
    from backend.schemas.canonical import JOB_POSITION_TYPE_LABELS_FA
    cached = _LOOKUP_CACHE.get("job_positions")
    if cached:
        return {"items": cached}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().get_job_position_types(), limit=100)
        if items:
            _LOOKUP_CACHE["job_positions"] = items
            return {"items": items}
    except Exception:
        pass
    fallback = [{"id": k, "title": v} for k, v in JOB_POSITION_TYPE_LABELS_FA.items()]
    return {"items": fallback}


@app.get("/api/lookups/states")
def lookup_states():
    cached = _LOOKUP_CACHE.get("states")
    if cached:
        return {"items": cached}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().get_all_states(), limit=100)
        if items:
            _LOOKUP_CACHE["states"] = items
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در استعلام لیست استان‌ها از سایت: {exc}")


@app.get("/api/lookups/cities")
def lookup_cities(state_id: int = Query(...)):
    cache_key = f"cities:{int(state_id)}"
    cached = _LOOKUP_CACHE.get(cache_key)
    if cached is not None:
        return {"items": cached}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().get_cities_by_state(int(state_id)), limit=300)
        _LOOKUP_CACHE[cache_key] = items
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در استعلام شهرهای استان {state_id}: {exc}")


@app.get("/api/lookups/occupations")
def lookup_occupations(q: str = Query(default="")):
    query = q.strip()
    cache_key = f"occ:{query.lower()}"
    if cache_key in _LOOKUP_CACHE:
        return {"items": _LOOKUP_CACHE[cache_key]}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().get_occupations(title=query or None), limit=40)
        _LOOKUP_CACHE[cache_key] = items
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در جستجوی عنوان شغلی از سایت: {exc}")


@app.get("/api/lookups/majors")
def lookup_majors(q: str = Query(default="")):
    query = q.strip()
    cache_key = f"maj:{query.lower()}"
    if cache_key in _LOOKUP_CACHE:
        return {"items": _LOOKUP_CACHE[cache_key]}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().get_majors(title=query or None), limit=40)
        _LOOKUP_CACHE[cache_key] = items
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در جستجوی رشته تحصیلی از سایت: {exc}")


@app.get("/api/lookups/universities")
def lookup_universities(q: str = Query(default="")):
    query = q.strip()
    if len(query) < 2:
        return {"items": []}
    cache_key = f"uni:{query.lower()}"
    if cache_key in _LOOKUP_CACHE:
        return {"items": _LOOKUP_CACHE[cache_key]}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().search_universities(title=query), limit=40)
        _LOOKUP_CACHE[cache_key] = items
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در جستجوی دانشگاه از سایت: {exc}")''',
            ),
        ],
        "main.py",
    )

    # ------------------------------------------------------------------
    # 2. frontend/index.html — Live Lookup Dropdowns + Unlimited Multi-Row Form
    # ------------------------------------------------------------------
    html_path = repo_root / "frontend" / "index.html"
    patch_file(
        html_path,
        [
            # A. Replace manualTabBody in renderCvDetail with full site-parity lookups + multi-row builders
            (
                '''            <!-- Section 2: Occupations (1st & 2nd Editable!) + Experience Years + Status -->
            <div class="grid grid-cols-1 md:grid-cols-4 gap-3 pt-2 border-t border-slate-100">
                <div>
                    <label class="block text-[11px] font-bold text-slate-600 mb-1">عنوان شغلی اول (occupationTitle)</label>
                    <input id="mfOcc1" type="text" value="${escapeHtml(career.occupation_title || '')}" class="w-full px-3 py-2 border border-slate-300 rounded-lg">
                </div>
                <div>
                    <label class="block text-[11px] font-bold text-teal-800 mb-1">عنوان شغلی دوم (قابل ویرایش دستی)</label>
                    <input id="mfOcc2" type="text" value="${escapeHtml(career.second_occupation_title || '')}" placeholder="مثلاً مهندس ابزار دقیق" class="w-full px-3 py-2 border border-teal-400 rounded-lg">
                </div>
                <div>
                    <label class="block text-[11px] font-bold text-slate-600 mb-1">مجموع سابقه کار (سال)</label>
                    <input id="mfExpYears" type="number" min="0" max="60" value="${escapeHtml(career.sum_of_experience_year ?? 0)}" class="w-full px-3 py-2 border border-slate-300 rounded-lg mono">
                </div>
                <div>
                    <label class="block text-[11px] font-bold text-slate-600 mb-1">وضعیت رزومه روی سایت</label>
                    <select id="mfSiteStatus" class="w-full px-3 py-2 border border-slate-300 rounded-lg bg-white">
                        ${_statusOptionsHtml(s.site_status)}
                    </select>
                </div>
            </div>

            <!-- Section 3: Large Clean Biography Editor -->
            <div class="pt-2 border-t border-slate-100">
                <label class="block text-[11px] font-bold text-slate-700 mb-1">درباره من (متن تمیز بدون تگ HTML — هنگام ذخیره خودکار استاندارد می‌شود)</label>
                <textarea id="mfBio" rows="9" class="w-full min-h-[210px] resize-y p-3 text-xs leading-7 border border-slate-300 rounded-xl">${escapeHtml(stripHtmlForEditor(detail.biography_draft_html || descs.job_seeker_description_html || ''))}</textarea>
            </div>

            <!-- Section 4: Existing Records + Quick Add Forms (Experience / Education / Course) -->
            <div class="grid grid-cols-1 lg:grid-cols-3 gap-4 pt-2 border-t border-slate-100">
                <div class="space-y-2">
                    <div class="font-bold text-slate-800">سوابق شغلی فعلی + افزودن سابقه جدید</div>
                    <ul class="space-y-1 max-h-32 overflow-y-auto">${existingExpsHtml}</ul>
                    <div class="p-2.5 bg-slate-50 border border-slate-200 rounded-xl space-y-1.5">
                        <input id="addExpTitle" type="text" placeholder="عنوان شغل و شرکت جدید..." class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
                        <div class="grid grid-cols-2 gap-1.5">
                            <input id="addExpStart" type="number" placeholder="سال شروع (مثلاً ۱۳۹۹)" class="px-2 py-1.5 border border-slate-300 rounded-lg bg-white mono">
                            <input id="addExpEnd" type="number" placeholder="سال پایان (خالی=اکنون)" class="px-2 py-1.5 border border-slate-300 rounded-lg bg-white mono">
                        </div>
                        <input id="addExpDesc" type="text" placeholder="شرح کوتاه وظایف..." class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
                    </div>
                </div>

                <div class="space-y-2">
                    <div class="font-bold text-slate-800">تحصیلات فعلی + افزودن مدرک جدید</div>
                    <ul class="space-y-1 max-h-32 overflow-y-auto">${existingEdusHtml}</ul>
                    <div class="p-2.5 bg-slate-50 border border-slate-200 rounded-xl space-y-1.5">
                        <input id="addEduLevel" type="text" placeholder="مقطع (مثلاً کارشناسی ارشد)" class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
                        <input id="addEduMajor" type="text" placeholder="رشته (مثلاً مهندسی برق)" class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
                        <input id="addEduUni" type="text" placeholder="نام دانشگاه..." class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
                        <div class="grid grid-cols-2 gap-1.5">
                            <input id="addEduStart" type="number" placeholder="شروع (۱۳۹۶)" class="px-2 py-1.5 border border-slate-300 rounded-lg bg-white mono">
                            <input id="addEduEnd" type="number" placeholder="پایان (۱۳۹۸)" class="px-2 py-1.5 border border-slate-300 rounded-lg bg-white mono">
                        </div>
                    </div>
                </div>

                <div class="space-y-2">
                    <div class="font-bold text-slate-800">دوره‌های فعلی + افزودن دوره جدید</div>
                    <ul class="space-y-1 max-h-32 overflow-y-auto">${existingCoursesHtml}</ul>
                    <div class="p-2.5 bg-slate-50 border border-slate-200 rounded-xl space-y-1.5">
                        <input id="addCourseTitle" type="text" placeholder="عنوان دوره (مثلاً HSE-MS)" class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
                        <input id="addCourseOrg" type="text" placeholder="سازمان برگزارکننده..." class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
                        <input id="addCourseYear" type="text" placeholder="سال اخذ (مثلاً ۱۴۰۰)" class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white mono">
                    </div>
                </div>
            </div>''',
                '''            <!-- Section 2: Live Site Lookups — Occupations (1st & 2nd), Positions, State & City, Experience & Status -->
            <div class="grid grid-cols-1 md:grid-cols-3 gap-3 pt-2 border-t border-slate-100">
                <div class="relative">
                    <label class="block text-[11px] font-bold text-slate-700 mb-1">عنوان شغلی اول (جستجوی زنده از سایت)</label>
                    <input id="mfOcc1" type="text" autocomplete="off" value="${escapeHtml(career.occupation_title || '')}"
                           oninput="liveLookupSearch('occupations', this.value, 'mfOcc1Menu', 'mfOcc1', 'mfOcc1Id')"
                           onfocus="liveLookupSearch('occupations', this.value, 'mfOcc1Menu', 'mfOcc1', 'mfOcc1Id')"
                           placeholder="تایپ کنید تا لیست سایت باز شود..."
                           class="w-full px-3 py-2 border border-slate-300 rounded-lg bg-white">
                    <input id="mfOcc1Id" type="hidden" value="${escapeHtml(career.occupation_id ?? '')}">
                    <div id="mfOcc1Menu" class="hidden absolute z-40 left-0 right-0 mt-1 max-h-48 overflow-y-auto bg-white border border-slate-300 rounded-xl shadow-lg divide-y divide-slate-100"></div>
                </div>
                <div class="relative">
                    <label class="block text-[11px] font-bold text-teal-800 mb-1">عنوان شغلی دوم (جستجوی زنده از سایت — ویرایش دستی آزاد)</label>
                    <input id="mfOcc2" type="text" autocomplete="off" value="${escapeHtml(career.second_occupation_title || s.second_occupation_title || '')}"
                           oninput="liveLookupSearch('occupations', this.value, 'mfOcc2Menu', 'mfOcc2', 'mfOcc2Id')"
                           onfocus="liveLookupSearch('occupations', this.value, 'mfOcc2Menu', 'mfOcc2', 'mfOcc2Id')"
                           placeholder="تایپ کنید تا لیست سایت باز شود..."
                           class="w-full px-3 py-2 border border-teal-400 rounded-lg bg-white">
                    <input id="mfOcc2Id" type="hidden" value="${escapeHtml(career.second_occupation_id ?? s.second_occupation_id ?? '')}">
                    <div id="mfOcc2Menu" class="hidden absolute z-40 left-0 right-0 mt-1 max-h-48 overflow-y-auto bg-white border border-teal-300 rounded-xl shadow-lg divide-y divide-slate-100"></div>
                </div>
                <div>
                    <label class="block text-[11px] font-bold text-slate-700 mb-1">وضعیت رزومه روی سایت</label>
                    <select id="mfSiteStatus" class="w-full px-3 py-2 border border-slate-300 rounded-lg bg-white">
                        ${_statusOptionsHtml(s.site_status)}
                    </select>
                </div>
                <div>
                    <label class="block text-[11px] font-bold text-slate-600 mb-1">رده / سمت شغلی اول (لیست سایت)</label>
                    <select id="mfPos1" class="w-full px-3 py-2 border border-slate-300 rounded-lg bg-white">
                        ${_jobPositionOptionsHtml(career.job_position_type_ref_id)}
                    </select>
                </div>
                <div>
                    <label class="block text-[11px] font-bold text-slate-600 mb-1">رده / سمت شغلی دوم (لیست سایت)</label>
                    <select id="mfPos2" class="w-full px-3 py-2 border border-slate-300 rounded-lg bg-white">
                        ${_jobPositionOptionsHtml(career.second_job_position_type_ref_id)}
                    </select>
                </div>
                <div>
                    <label class="block text-[11px] font-bold text-slate-600 mb-1">مجموع سابقه کار (سال)</label>
                    <input id="mfExpYears" type="number" min="0" max="60" value="${escapeHtml(career.sum_of_experience_year ?? 0)}" class="w-full px-3 py-2 border border-slate-300 rounded-lg mono">
                </div>
                <div>
                    <label class="block text-[11px] font-bold text-slate-600 mb-1">استان محل سکونت (استعلام زنده سایت)</label>
                    <select id="mfStateId" onchange="onManualStateChanged(this.value)" class="w-full px-3 py-2 border border-slate-300 rounded-lg bg-white">
                        <option value="${escapeHtml(ident.state_id ?? '')}">${escapeHtml(ident.state_title || 'در حال بارگذاری استان‌ها...')}</option>
                    </select>
                </div>
                <div>
                    <label class="block text-[11px] font-bold text-slate-600 mb-1">شهر محل سکونت (بر اساس استان)</label>
                    <select id="mfCityId" class="w-full px-3 py-2 border border-slate-300 rounded-lg bg-white">
                        <option value="${escapeHtml(ident.city_id ?? '')}">${escapeHtml(ident.city_title || 'ابتدا استان را انتخاب کنید...')}</option>
                    </select>
                </div>
                <div class="flex items-end">
                    <div class="w-full p-2 bg-slate-50 border border-slate-200 rounded-lg text-[11px] text-slate-600">
                        مهارت‌های ثبت‌شده در سایت:
                        <span class="font-bold text-slate-800">${escapeHtml(((canonical.skills || []).map(sk => sk.title || sk.skill_title).filter(Boolean).join('، ')) || 'ثبت نشده')}</span>
                    </div>
                </div>
            </div>

            <!-- Section 3: Large Clean Biography Editor -->
            <div class="pt-2 border-t border-slate-100">
                <label class="block text-[11px] font-bold text-slate-700 mb-1">درباره من (متن تمیز بدون تگ HTML — هنگام ذخیره خودکار استاندارد می‌شود)</label>
                <textarea id="mfBio" rows="9" class="w-full min-h-[210px] resize-y p-3 text-xs leading-7 border border-slate-300 rounded-xl">${escapeHtml(stripHtmlForEditor(detail.biography_draft_html || descs.job_seeker_description_html || ''))}</textarea>
            </div>

            <!-- Section 4: Unlimited Multi-Row Builders (Experiences, Educations with Live Lookups, Courses) -->
            <div class="grid grid-cols-1 lg:grid-cols-3 gap-4 pt-2 border-t border-slate-100">
                <!-- Experiences -->
                <div class="space-y-2">
                    <div class="flex items-center justify-between gap-2">
                        <div class="font-bold text-slate-800">سوابق شغلی فعلی + افزودن چندتایی</div>
                        <button type="button" onclick="addManualExpRow()" class="px-2.5 py-1 bg-teal-600 hover:bg-teal-700 text-white rounded-lg text-[11px] font-bold">+ سابقه جدید</button>
                    </div>
                    <ul class="space-y-1 max-h-32 overflow-y-auto">${existingExpsHtml}</ul>
                    <div id="manualExpRows" class="space-y-2"></div>
                </div>

                <!-- Educations -->
                <div class="space-y-2">
                    <div class="flex items-center justify-between gap-2">
                        <div class="font-bold text-slate-800">تحصیلات فعلی + افزودن چندتایی (استعلام زنده)</div>
                        <button type="button" onclick="addManualEduRow()" class="px-2.5 py-1 bg-indigo-600 hover:bg-indigo-700 text-white rounded-lg text-[11px] font-bold">+ مدرک جدید</button>
                    </div>
                    <ul class="space-y-1 max-h-32 overflow-y-auto">${existingEdusHtml}</ul>
                    <div id="manualEduRows" class="space-y-2"></div>
                </div>

                <!-- Courses -->
                <div class="space-y-2">
                    <div class="flex items-center justify-between gap-2">
                        <div class="font-bold text-slate-800">دوره‌های فعلی + افزودن چندتایی</div>
                        <button type="button" onclick="addManualCourseRow()" class="px-2.5 py-1 bg-amber-600 hover:bg-amber-700 text-white rounded-lg text-[11px] font-bold">+ دوره جدید</button>
                    </div>
                    <ul class="space-y-1 max-h-32 overflow-y-auto">${existingCoursesHtml}</ul>
                    <div id="manualCourseRows" class="space-y-2"></div>
                </div>
            </div>''',
            ),
            # B. Initialize manual form lookups & initial rows whenever manual tab is rendered
            (
                '''        <!-- Rules Report & Per-CV Audit Log -->
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div class="bg-white border border-slate-200 rounded-2xl p-4 space-y-2">
                <div class="flex items-center justify-between">
                    <h3 class="font-bold text-xs text-slate-800">گزارش ارزیابی قوانین نسخه ۲.۳</h3>''',
                '''        <!-- Rules Report & Per-CV Audit Log -->
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div class="bg-white border border-slate-200 rounded-2xl p-4 space-y-2">
                <div class="flex items-center justify-between">
                    <h3 class="font-bold text-xs text-slate-800">گزارش ارزیابی قوانین نسخه ۲.۳</h3>''',
            ),
            (
                '''                <div class="space-y-1.5 max-h-56 overflow-y-auto">
                    ${auditHtml || '<div class="text-xs text-slate-400">هنوز عملیاتی برای این رزومه ثبت نشده است.</div>'}
                </div>
            </div>
        </div>
    `;
}''',
                '''                <div class="space-y-1.5 max-h-56 overflow-y-auto">
                    ${auditHtml || '<div class="text-xs text-slate-400">هنوز عملیاتی برای این رزومه ثبت نشده است.</div>'}
                </div>
            </div>
        </div>
    `;
    if (gCvSubTab === 'manual') {
        initManualFormLookups(detail);
    }
}

// ============================================================================
// Wave 9: Live Site Lookup Helpers & Unlimited Multi-Row Form Builders
// ============================================================================
const gLookupTimers = {};
let gCachedStates = null;
let gCachedJobPositions = [
    { id: 45, title: 'کارشناس' },
    { id: 50, title: 'کارشناس ارشد' },
    { id: 46, title: 'تکنسین' },
    { id: 51, title: 'اپراتور' },
    { id: 48, title: 'سرپرست' },
    { id: 52, title: 'سوپروایزر' },
    { id: 47, title: 'رئیس' },
    { id: 53, title: 'مدیر' },
    { id: 49, title: 'کارآموز' },
    { id: 55, title: 'فارغ التحصیل' },
    { id: 54, title: 'کارگر' },
];
const gEducationLevels = [
    { id: 40, title: 'دیپلم' },
    { id: 80, title: 'کاردانی / فوق دیپلم' },
    { id: 50, title: 'کارشناسی' },
    { id: 60, title: 'کارشناسی ارشد' },
    { id: 70, title: 'دکترا' },
    { id: 0, title: 'عمومی' },
];
let gManualRowSeq = 0;

function _jobPositionOptionsHtml(selectedId) {
    return '<option value="">— انتخاب از لیست سایت —</option>' +
        gCachedJobPositions.map(p =>
            `<option value="${p.id}" ${String(selectedId) === String(p.id) ? 'selected' : ''}>${escapeHtml(p.title)}</option>`
        ).join('');
}

function _eduLevelOptionsHtml(selectedId = '') {
    return '<option value="">— انتخاب مقطع تحصیلی (لیست سایت) —</option>' +
        gEducationLevels.map(e =>
            `<option value="${e.id}" ${String(selectedId) === String(e.id) ? 'selected' : ''}>${escapeHtml(e.title)}</option>`
        ).join('');
}

function liveLookupSearch(kind, query, menuId, inputId, hiddenId) {
    const menu = document.getElementById(menuId);
    if (!menu) return;
    const q = (query || '').trim();
    if (kind === 'universities' && q.length < 2) {
        menu.innerHTML = '<div class="p-2 text-[11px] text-slate-400">حداقل ۲ حرف از نام دانشگاه را تایپ کنید...</div>';
        menu.classList.remove('hidden');
        return;
    }
    clearTimeout(gLookupTimers[menuId]);
    menu.innerHTML = '<div class="p-2 text-[11px] text-indigo-600">🔄 در حال استعلام زنده از سایت...</div>';
    menu.classList.remove('hidden');

    gLookupTimers[menuId] = setTimeout(async () => {
        try {
            const data = await apiFetch(`/api/lookups/${kind}?q=${encodeURIComponent(q)}`);
            const items = data.items || [];
            if (!items.length) {
                menu.innerHTML = '<div class="p-2 text-[11px] text-slate-400">موردی در لیست سایت یافت نشد.</div>';
                return;
            }
            menu.innerHTML = items.map(it => `
                <button type="button"
                        onmousedown="selectLiveLookupItem('${escapeHtml(menuId)}', '${escapeHtml(inputId)}', '${escapeHtml(hiddenId)}', '${escapeHtml(String(it.id))}', '${escapeHtml(it.title).replace(/'/g, '&#39;')}')"
                        class="w-full text-right px-3 py-1.5 text-xs hover:bg-teal-50 flex items-center justify-between gap-2">
                    <span class="font-bold text-slate-800">${escapeHtml(it.title)}</span>
                    <span class="mono text-[10px] text-slate-400">#${escapeHtml(String(it.id))}</span>
                </button>`).join('');
        } catch (err) {
            menu.innerHTML = `<div class="p-2 text-[11px] text-rose-600">${escapeHtml(err.message)}</div>`;
        }
    }, 260);
}

function selectLiveLookupItem(menuId, inputId, hiddenId, idVal, titleVal) {
    const inp = document.getElementById(inputId);
    const hid = document.getElementById(hiddenId);
    const menu = document.getElementById(menuId);
    if (inp) inp.value = titleVal;
    if (hid) hid.value = idVal;
    if (menu) menu.classList.add('hidden');
}

document.addEventListener('click', (e) => {
    if (!e.target.closest('.relative')) {
        document.querySelectorAll('[id$="Menu"]').forEach(m => m.classList.add('hidden'));
    }
});

async function initManualFormLookups(detail) {
    const ident = (detail.canonical || {}).identity || {};
    const career = (detail.canonical || {}).career || {};

    // 1. Load live job positions once
    try {
        const posData = await apiFetch('/api/lookups/job-positions');
        if (posData.items && posData.items.length) {
            gCachedJobPositions = posData.items;
            const p1 = document.getElementById('mfPos1');
            const p2 = document.getElementById('mfPos2');
            if (p1) p1.innerHTML = _jobPositionOptionsHtml(career.job_position_type_ref_id);
            if (p2) p2.innerHTML = _jobPositionOptionsHtml(career.second_job_position_type_ref_id);
        }
    } catch {}

    // 2. Load live states & cascade cities
    try {
        if (!gCachedStates) {
            const stData = await apiFetch('/api/lookups/states');
            gCachedStates = stData.items || [];
        }
        const stSel = document.getElementById('mfStateId');
        if (stSel && gCachedStates.length) {
            stSel.innerHTML = '<option value="">— انتخاب استان (لیست سایت) —</option>' +
                gCachedStates.map(st =>
                    `<option value="${st.id}" ${String(ident.state_id) === String(st.id) ? 'selected' : ''}>${escapeHtml(st.title)}</option>`
                ).join('');
            if (ident.state_id) {
                await onManualStateChanged(ident.state_id, ident.city_id);
            }
        }
    } catch (err) {
        console.warn('States lookup error:', err);
    }

    // 3. Seed 1 empty builder row in each section if empty
    if (document.getElementById('manualExpRows') && !document.getElementById('manualExpRows').children.length) addManualExpRow();
    if (document.getElementById('manualEduRows') && !document.getElementById('manualEduRows').children.length) addManualEduRow();
    if (document.getElementById('manualCourseRows') && !document.getElementById('manualCourseRows').children.length) addManualCourseRow();
}

async function onManualStateChanged(stateId, preselectCityId = null) {
    const citySel = document.getElementById('mfCityId');
    if (!citySel) return;
    if (!stateId) {
        citySel.innerHTML = '<option value="">ابتدا استان را انتخاب کنید...</option>';
        return;
    }
    citySel.innerHTML = '<option value="">🔄 در حال دریافت شهرها از سایت...</option>';
    try {
        const data = await apiFetch(`/api/lookups/cities?state_id=${encodeURIComponent(stateId)}`);
        const cities = data.items || [];
        citySel.innerHTML = '<option value="">— انتخاب شهر —</option>' +
            cities.map(c =>
                `<option value="${c.id}" ${String(preselectCityId) === String(c.id) ? 'selected' : ''}>${escapeHtml(c.title)}</option>`
            ).join('');
    } catch (err) {
        citySel.innerHTML = `<option value="">خطا در دریافت شهرها</option>`;
    }
}

function addManualExpRow() {
    const box = document.getElementById('manualExpRows');
    if (!box) return;
    const rid = ++gManualRowSeq;
    const div = document.createElement('div');
    div.className = 'manual-exp-row p-2.5 bg-slate-50 border border-slate-200 rounded-xl space-y-1.5 relative';
    div.innerHTML = `
        <div class="flex items-center justify-between text-[10px] text-slate-500">
            <span class="font-bold">سابقه جدید #${rid}</span>
            <button type="button" onclick="this.closest('.manual-exp-row').remove()" class="text-rose-600 hover:underline font-bold">✕ حذف</button>
        </div>
        <input type="text" data-field="title" placeholder="عنوان شغل و نام شرکت..." class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
        <select data-field="jobPositionTypeRefId" class="w-full px-2 py-1.5 border border-slate-300 rounded-lg bg-white text-[11px]">
            ${_jobPositionOptionsHtml('')}
        </select>
        <div class="grid grid-cols-2 gap-1.5">
            <input type="number" data-field="startYear" placeholder="سال شروع (۱۳۹۹)" class="px-2 py-1.5 border border-slate-300 rounded-lg bg-white mono">
            <input type="number" data-field="endYear" placeholder="پایان (خالی=اکنون)" class="px-2 py-1.5 border border-slate-300 rounded-lg bg-white mono">
        </div>
        <input type="text" data-field="description" placeholder="شرح کوتاه وظایف..." class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
    `;
    box.appendChild(div);
}

function addManualEduRow() {
    const box = document.getElementById('manualEduRows');
    if (!box) return;
    const rid = ++gManualRowSeq;
    const majInp = `eduMajInp_${rid}`, majHid = `eduMajHid_${rid}`, majMenu = `eduMajMenu_${rid}`;
    const uniInp = `eduUniInp_${rid}`, uniHid = `eduUniHid_${rid}`, uniMenu = `eduUniMenu_${rid}`;
    const div = document.createElement('div');
    div.className = 'manual-edu-row p-2.5 bg-slate-50 border border-slate-200 rounded-xl space-y-1.5';
    div.innerHTML = `
        <div class="flex items-center justify-between text-[10px] text-slate-500">
            <span class="font-bold">مدرک جدید #${rid}</span>
            <button type="button" onclick="this.closest('.manual-edu-row').remove()" class="text-rose-600 hover:underline font-bold">✕ حذف</button>
        </div>
        <select data-field="educationLevel" class="w-full px-2 py-1.5 border border-indigo-300 rounded-lg bg-white text-[11px] font-bold">
            ${_eduLevelOptionsHtml('')}
        </select>
        <div class="relative">
            <input id="${majInp}" type="text" autocomplete="off" data-field="majorsrefTitle"
                   oninput="liveLookupSearch('majors', this.value, '${majMenu}', '${majInp}', '${majHid}')"
                   onfocus="liveLookupSearch('majors', this.value, '${majMenu}', '${majInp}', '${majHid}')"
                   placeholder="رشته تحصیلی (جستجوی زنده از سایت)..."
                   class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
            <input id="${majHid}" type="hidden" data-field="majorsrefId" value="">
            <div id="${majMenu}" class="hidden absolute z-40 left-0 right-0 mt-1 max-h-40 overflow-y-auto bg-white border border-slate-300 rounded-xl shadow-lg divide-y divide-slate-100"></div>
        </div>
        <div class="relative">
            <input id="${uniInp}" type="text" autocomplete="off" data-field="universityRefTitle"
                   oninput="liveLookupSearch('universities', this.value, '${uniMenu}', '${uniInp}', '${uniHid}')"
                   onfocus="liveLookupSearch('universities', this.value, '${uniMenu}', '${uniInp}', '${uniHid}')"
                   placeholder="نام دانشگاه (حداقل ۲ حرف تایپ کنید)..."
                   class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
            <input id="${uniHid}" type="hidden" data-field="universityRefId" value="">
            <div id="${uniMenu}" class="hidden absolute z-40 left-0 right-0 mt-1 max-h-40 overflow-y-auto bg-white border border-slate-300 rounded-xl shadow-lg divide-y divide-slate-100"></div>
        </div>
        <div class="grid grid-cols-2 gap-1.5">
            <input type="number" data-field="startYear" placeholder="شروع (۱۳۹۶)" class="px-2 py-1.5 border border-slate-300 rounded-lg bg-white mono">
            <input type="number" data-field="endYear" placeholder="پایان (۱۳۹۸)" class="px-2 py-1.5 border border-slate-300 rounded-lg bg-white mono">
        </div>
    `;
    box.appendChild(div);
}

function addManualCourseRow() {
    const box = document.getElementById('manualCourseRows');
    if (!box) return;
    const rid = ++gManualRowSeq;
    const div = document.createElement('div');
    div.className = 'manual-course-row p-2.5 bg-slate-50 border border-slate-200 rounded-xl space-y-1.5';
    div.innerHTML = `
        <div class="flex items-center justify-between text-[10px] text-slate-500">
            <span class="font-bold">دوره جدید #${rid}</span>
            <button type="button" onclick="this.closest('.manual-course-row').remove()" class="text-rose-600 hover:underline font-bold">✕ حذف</button>
        </div>
        <input type="text" data-field="title" placeholder="عنوان دوره (مثلاً HSE-MS)" class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
        <input type="text" data-field="organization" placeholder="سازمان برگزارکننده..." class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white">
        <input type="text" data-field="issueYear" placeholder="سال اخذ (مثلاً ۱۴۰۰)" class="w-full px-2.5 py-1.5 border border-slate-300 rounded-lg bg-white mono">
    `;
    box.appendChild(div);
}''',
            ),
            # C. Update saveFullManualForm to collect all live lookup IDs + unlimited multi-rows
            (
                '''    const approvedFields = {
        firstName: (document.getElementById('mfFirstName')?.value || '').trim(),
        lastName: (document.getElementById('mfLastName')?.value || '').trim(),
        englishName: (document.getElementById('mfEnglishName')?.value || '').trim(),
        nationalCode: (document.getElementById('mfNationalCode')?.value || '').trim(),
        mobile: (document.getElementById('mfMobile')?.value || '').trim(),
        email: (document.getElementById('mfEmail')?.value || '').trim(),
        occupationTitle: (document.getElementById('mfOcc1')?.value || '').trim(),
        secondOccupationTitle: (document.getElementById('mfOcc2')?.value || '').trim(),
        sumOfExperienceYear: parseInt(document.getElementById('mfExpYears')?.value || '0', 10) || 0,
    };

    const addExpTitle = (document.getElementById('addExpTitle')?.value || '').trim();
    if (addExpTitle) {
        const sy = parseInt(document.getElementById('addExpStart')?.value || '', 10) || null;
        const ey = parseInt(document.getElementById('addExpEnd')?.value || '', 10) || null;
        approvedFields.new_job_experiences = [{
            title: addExpTitle,
            startYear: sy,
            endYear: ey,
            isWorking: !ey,
            description: (document.getElementById('addExpDesc')?.value || '').trim(),
        }];
    }

    const addEduMajor = (document.getElementById('addEduMajor')?.value || '').trim();
    const addEduLevel = (document.getElementById('addEduLevel')?.value || '').trim();
    const addEduUni = (document.getElementById('addEduUni')?.value || '').trim();
    if (addEduMajor || addEduLevel || addEduUni) {
        approvedFields.new_educational_records = [{
            title: `${addEduLevel} ${addEduMajor}`.trim(),
            educationLevel: addEduLevel,
            majorsrefTitle: addEduMajor,
            universityRefTitle: addEduUni,
            startYear: parseInt(document.getElementById('addEduStart')?.value || '', 10) || null,
            endYear: parseInt(document.getElementById('addEduEnd')?.value || '', 10) || null,
        }];
    }

    const addCourseTitle = (document.getElementById('addCourseTitle')?.value || '').trim();
    if (addCourseTitle) {
        approvedFields.new_course_documents = [{
            title: addCourseTitle,
            organization: (document.getElementById('addCourseOrg')?.value || '').trim(),
            issueYear: (document.getElementById('addCourseYear')?.value || '').trim() || null,
            description: '',
        }];
    }''',
                '''    const _intOrNull = (id) => {
        const v = (document.getElementById(id)?.value || '').trim();
        if (!v) return null;
        const n = parseInt(v, 10);
        return isNaN(n) ? null : n;
    };
    const approvedFields = {
        firstName: (document.getElementById('mfFirstName')?.value || '').trim(),
        lastName: (document.getElementById('mfLastName')?.value || '').trim(),
        englishName: (document.getElementById('mfEnglishName')?.value || '').trim(),
        nationalCode: (document.getElementById('mfNationalCode')?.value || '').trim(),
        mobile: (document.getElementById('mfMobile')?.value || '').trim(),
        email: (document.getElementById('mfEmail')?.value || '').trim(),
        occupationTitle: (document.getElementById('mfOcc1')?.value || '').trim(),
        secondOccupationTitle: (document.getElementById('mfOcc2')?.value || '').trim(),
        sumOfExperienceYear: parseInt(document.getElementById('mfExpYears')?.value || '0', 10) || 0,
    };
    const occ1Id = _intOrNull('mfOcc1Id');
    const occ2Id = _intOrNull('mfOcc2Id');
    const pos1Id = _intOrNull('mfPos1');
    const pos2Id = _intOrNull('mfPos2');
    const stId = _intOrNull('mfStateId');
    const ctId = _intOrNull('mfCityId');
    if (occ1Id !== null) approvedFields.occupationId = occ1Id;
    if (occ2Id !== null) approvedFields.secondOccupationId = occ2Id;
    if (pos1Id !== null) approvedFields.jobPositionTypeRefId = pos1Id;
    if (pos2Id !== null) approvedFields.secondJobPositionTypeRefId = pos2Id;
    if (stId !== null) approvedFields.stateId = stId;
    if (ctId !== null) approvedFields.cityId = ctId;

    // Collect unlimited Experience rows
    const newExps = [];
    document.querySelectorAll('#manualExpRows .manual-exp-row').forEach(row => {
        const title = (row.querySelector('[data-field="title"]')?.value || '').trim();
        if (!title) return;
        const sy = parseInt(row.querySelector('[data-field="startYear"]')?.value || '', 10) || null;
        const ey = parseInt(row.querySelector('[data-field="endYear"]')?.value || '', 10) || null;
        const pos = parseInt(row.querySelector('[data-field="jobPositionTypeRefId"]')?.value || '', 10) || null;
        newExps.push({
            title,
            jobPositionTypeRefId: pos,
            startYear: sy,
            endYear: ey,
            isWorking: !ey,
            description: (row.querySelector('[data-field="description"]')?.value || '').trim(),
        });
    });
    if (newExps.length) approvedFields.new_job_experiences = newExps;

    // Collect unlimited Education rows (official level code + live major/university IDs)
    const newEdus = [];
    document.querySelectorAll('#manualEduRows .manual-edu-row').forEach(row => {
        const lvlVal = (row.querySelector('[data-field="educationLevel"]')?.value || '').trim();
        const majTitle = (row.querySelector('[data-field="majorsrefTitle"]')?.value || '').trim();
        const uniTitle = (row.querySelector('[data-field="universityRefTitle"]')?.value || '').trim();
        if (!lvlVal && !majTitle && !uniTitle) return;
        const lvlInt = lvlVal ? parseInt(lvlVal, 10) : null;
        const majId = parseInt(row.querySelector('[data-field="majorsrefId"]')?.value || '', 10) || null;
        const uniId = parseInt(row.querySelector('[data-field="universityRefId"]')?.value || '', 10) || null;
        const lvlObj = gEducationLevels.find(x => x.id === lvlInt);
        newEdus.push({
            title: `${lvlObj ? lvlObj.title : ''} ${majTitle}`.trim() || majTitle || uniTitle,
            educationLevel: lvlInt !== null ? lvlInt : (lvlObj ? lvlObj.title : ''),
            majorsrefId: majId,
            majorsrefTitle: majTitle,
            universityRefId: uniId,
            universityRefTitle: uniTitle,
            startYear: parseInt(row.querySelector('[data-field="startYear"]')?.value || '', 10) || null,
            endYear: parseInt(row.querySelector('[data-field="endYear"]')?.value || '', 10) || null,
        });
    });
    if (newEdus.length) approvedFields.new_educational_records = newEdus;

    // Collect unlimited Course rows
    const newCourses = [];
    document.querySelectorAll('#manualCourseRows .manual-course-row').forEach(row => {
        const title = (row.querySelector('[data-field="title"]')?.value || '').trim();
        if (!title) return;
        newCourses.push({
            title,
            organization: (row.querySelector('[data-field="organization"]')?.value || '').trim(),
            issueYear: (row.querySelector('[data-field="issueYear"]')?.value || '').trim() || null,
            description: '',
        });
    });
    if (newCourses.length) approvedFields.new_course_documents = newCourses;''',
            ),
        ],
        "index.html",
    )

    print("\n✅ Wave 9 (Full Site-Parity Manual Form & Live Lookups) applied successfully!")


if __name__ == "__main__":
    main()