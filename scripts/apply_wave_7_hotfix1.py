#!/usr/bin/env python3
"""
Wave 7 Hotfix 1 — Live Portal Filter Sync Fix, Exact Site Ordering & Second Occupation Display
Target repo: agent_iranoiljob (v2.3 Operator Studio)

Fixes:
1. Fixes bug where clicking status filters (e.g. 30 Awaiting User Answer) showed 0 resumes:
   - `crawler.py` now returns `synced_ids` (in exact portal order) and `synced_count`.
   - `main.py` mirror_portal pruning only prunes when `live_ids` is non-empty OR site truly has 0 items.
2. Exact site ordering (`SortColumn=Id, SortDirection=desc`):
   - `repository.py` orders `list_all()` by numeric `CAST(cv_id AS INTEGER) DESC`.
3. Live portal fetch + clear loading UX on EVERY filter:
   - Selecting any status in `#filterSiteStatus` or top `#portalStatsBar` fetches live from portal,
     shows an animated loading indicator inside `#cvListContainer` & `#liveActivityBar`, and highlights active filter.
4. Second Job Title (`secondOccupationTitle`) read & displayed everywhere:
   - `cv_parser.py` extracts `secondOccupationTitle`/`secondOccupationId` with nested/jobSeeker fallbacks.
   - `repository.py` always refreshes primary & secondary occupation metadata on sync.
   - `main.py` falls back to `canonical.career.second_occupation_title` if DB column was null.
   - `index.html` displays `عنوان دوم` in both the sidebar card and the CV detail header badge + manual form.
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
            raise RuntimeError(f"[{label}] Could not find expected block in {path}:\n{old[:240]}")
        text = text.replace(old, new, 1)
        changed += 1
    path.write_text(text, encoding="utf-8")
    print(f"OK [{label}] {path.name} ({changed} patch(es) applied)")


def main() -> None:
    repo_root = pathlib.Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else pathlib.Path.cwd().resolve()
    print(f"Applying Wave 7 Hotfix 1 to: {repo_root}")

    # ------------------------------------------------------------------
    # 1. backend/rpa/crawler.py
    # ------------------------------------------------------------------
    crawler_path = repo_root / "backend" / "rpa" / "crawler.py"
    patch_file(
        crawler_path,
        [
            (
                '''        if not items and status_filter == str(int(SiteResumeStatus.NOT_REVIEWED)):
            return {
                "success": True,
                "indexed_count": 0,
                "new_count": 0,
                "total_on_site": 0,
                "status_used": "60",
                "message": "در حال حاضر رزومه بررسی‌نشده (کد ۶۰) روی سایت وجود ندارد.",
            }

        os.makedirs(PDFS_DIR, exist_ok=True)
        db = SessionLocal()
        indexed_count = 0
        new_count = 0

        try:
            for item in items:
                cv_id = str(item["id"])''',
                '''        if not items:
            status_label_empty = (
                SITE_STATUS_LABELS_FA.get(int(actual_status), f"کد {actual_status}")
                if str(actual_status).isdigit()
                else str(actual_status)
            )
            return {
                "success": True,
                "indexed_count": 0,
                "synced_count": 0,
                "synced_ids": [],
                "new_count": 0,
                "total_on_site": int(total_on_site or 0),
                "status_used": str(actual_status),
                "message": f"در حال حاضر رزومه‌ای در بخش «{status_label_empty}» روی سایت وجود ندارد.",
            }

        os.makedirs(PDFS_DIR, exist_ok=True)
        db = SessionLocal()
        indexed_count = 0
        new_count = 0
        synced_ids: List[str] = []

        try:
            for item in items:
                cv_id = str(item["id"])
                synced_ids.append(cv_id)''',
            ),
            (
                '''            return {
                "success": True,
                "indexed_count": indexed_count,
                "new_count": new_count,
                "total_on_site": total_on_site,
                "status_used": actual_status,
                "message": f"تعداد {indexed_count} رزومه از بخش «{status_label_fa}» با باندل کامل ۶ اندپوینتی همگام‌سازی شد.",
            }''',
                '''            return {
                "success": True,
                "indexed_count": indexed_count,
                "synced_count": indexed_count,
                "synced_ids": synced_ids,
                "new_count": new_count,
                "total_on_site": total_on_site,
                "status_used": actual_status,
                "message": f"تعداد {indexed_count} رزومه از بخش «{status_label_fa}» با باندل کامل ۶ اندپوینتی همگام‌سازی شد.",
            }''',
            ),
        ],
        "crawler.py",
    )

    # ------------------------------------------------------------------
    # 2. backend/rpa/cv_parser.py
    # ------------------------------------------------------------------
    parser_path = repo_root / "backend" / "rpa" / "cv_parser.py"
    patch_file(
        parser_path,
        [
            (
                '''        second_occupation_id=root.get("secondOccupationId"),
        second_occupation_title=_clean_str(root.get("secondOccupationTitle")),''',
                '''        second_occupation_id=(
            root.get("secondOccupationId")
            or (root.get("secondOccupation") or {}).get("id")
            or js.get("secondOccupationId")
        ),
        second_occupation_title=(
            _clean_str(root.get("secondOccupationTitle"))
            or _clean_str((root.get("secondOccupation") or {}).get("title"))
            or _clean_str(js.get("secondOccupationTitle"))
        ),''',
            ),
        ],
        "cv_parser.py",
    )

    # ------------------------------------------------------------------
    # 3. backend/database/repository.py
    # ------------------------------------------------------------------
    repo_path = repo_root / "backend" / "database" / "repository.py"
    patch_file(
        repo_path,
        [
            (
                "from sqlalchemy.orm import Session",
                "from sqlalchemy import Integer, cast\nfrom sqlalchemy.orm import Session",
            ),
            (
                '''        # Always refresh live site metadata
        existing.site_status = int(site_status)
        existing.job_seeker_id = job_seeker_id or existing.job_seeker_id
        existing.last_synced_at = now
        existing.updated_at = now''',
                '''        # Always refresh live site metadata (including primary & secondary job titles)
        existing.site_status = int(site_status)
        existing.job_seeker_id = job_seeker_id or existing.job_seeker_id
        if career.get("occupation_id") is not None:
            existing.occupation_id = career.get("occupation_id")
        if career.get("occupation_title"):
            existing.occupation_title = career.get("occupation_title")
        if career.get("second_occupation_id") is not None:
            existing.second_occupation_id = career.get("second_occupation_id")
        if career.get("second_occupation_title") is not None:
            existing.second_occupation_title = career.get("second_occupation_title")
        if career.get("second_job_position_type_ref_id") is not None:
            existing.second_job_position_type_ref_id = career.get("second_job_position_type_ref_id")
        existing.last_synced_at = now
        existing.updated_at = now''',
            ),
            (
                "        return q.order_by(CvRecord.discovered_at.desc()).offset(offset).limit(limit).all()",
                "        # Exact site order: SortColumn='Id', SortDirection='desc' (numeric CV ID descending)\n"
                "        return q.order_by(cast(CvRecord.cv_id, Integer).desc(), CvRecord.discovered_at.desc()).offset(offset).limit(limit).all()",
            ),
        ],
        "repository.py",
    )

    # ------------------------------------------------------------------
    # 4. backend/main.py
    # ------------------------------------------------------------------
    main_path = repo_root / "backend" / "main.py"
    patch_file(
        main_path,
        [
            (
                '''def _serialize_cv_summary(rec: CvRecord) -> Dict[str, Any]:
    return {
        "cv_id": rec.cv_id,
        "job_seeker_id": rec.job_seeker_id,
        "applicant_name": rec.applicant_name,
        "source_url": rec.source_url,
        "site_status": rec.site_status,
        "site_status_label_fa": SITE_STATUS_LABELS_FA.get(rec.site_status, str(rec.site_status)),
        "local_pipeline_status": rec.local_pipeline_status,
        "pipeline_status": rec.pipeline_status,
        "app_sub_status": rec.app_sub_status,
        "occupation_id": rec.occupation_id,
        "occupation_title": rec.occupation_title,
        "second_occupation_id": rec.second_occupation_id,
        "second_occupation_title": rec.second_occupation_title,''',
                '''def _serialize_cv_summary(rec: CvRecord) -> Dict[str, Any]:
    second_occ_id = rec.second_occupation_id
    second_occ_title = rec.second_occupation_title
    if not second_occ_title and rec.canonical_json:
        c_obj = _safe_json_load(rec.canonical_json, {})
        c_career = (c_obj or {}).get("career") or {}
        if c_career.get("second_occupation_title"):
            second_occ_title = c_career.get("second_occupation_title")
        if second_occ_id is None and c_career.get("second_occupation_id") is not None:
            second_occ_id = c_career.get("second_occupation_id")
    return {
        "cv_id": rec.cv_id,
        "job_seeker_id": rec.job_seeker_id,
        "applicant_name": rec.applicant_name,
        "source_url": rec.source_url,
        "site_status": rec.site_status,
        "site_status_label_fa": SITE_STATUS_LABELS_FA.get(rec.site_status, str(rec.site_status)),
        "local_pipeline_status": rec.local_pipeline_status,
        "pipeline_status": rec.pipeline_status,
        "app_sub_status": rec.app_sub_status,
        "occupation_id": rec.occupation_id,
        "occupation_title": rec.occupation_title,
        "second_occupation_id": second_occ_id,
        "second_occupation_title": second_occ_title,''',
            ),
            (
                '''    if mirror_portal and isinstance(res, dict) and res.get("status") != "error":
        live_ids = {str(x) for x in (res.get("synced_ids") or res.get("cv_ids") or [])}
        status_str = str(status).strip().upper()
        if status_str.isdigit():
            st_int = int(status_str)
            stale_q = db.query(CvRecord).filter(CvRecord.site_status == st_int)
            removed = 0
            for row in stale_q.all():
                if str(row.cv_id) not in live_ids:
                    db.delete(row)
                    removed += 1
            if removed:
                db.commit()
                res["pruned_stale_count"] = removed''',
                '''    if mirror_portal and isinstance(res, dict) and res.get("success", True) and res.get("status") != "error":
        live_ids = {str(x) for x in (res.get("synced_ids") or res.get("cv_ids") or [])}
        total_on_site = res.get("total_on_site")
        indexed_cnt = res.get("indexed_count", res.get("synced_count", 0))
        status_str = str(status).strip().upper()
        # Safe mirror pruning: only prune when we have verified live_ids OR site truly reports 0 records
        can_prune = bool(live_ids) or (total_on_site == 0 and indexed_cnt == 0)
        if status_str.isdigit() and can_prune:
            st_int = int(status_str)
            stale_q = db.query(CvRecord).filter(CvRecord.site_status == st_int)
            removed = 0
            for row in stale_q.all():
                if str(row.cv_id) not in live_ids:
                    db.delete(row)
                    removed += 1
            if removed:
                db.commit()
                res["pruned_stale_count"] = removed''',
            ),
        ],
        "main.py",
    )

    # ------------------------------------------------------------------
    # 5. frontend/index.html
    # ------------------------------------------------------------------
    html_path = repo_root / "frontend" / "index.html"
    patch_file(
        html_path,
        [
            (
                '''            <button onclick="syncPortalWithStatus('ALL')" class="px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-800 font-bold flex items-center gap-1.5" title="همگام‌سازی جدیدترین رزومه‌ها">
                <span>همه</span><span id="pStatAll" class="mono text-teal-700">—</span>
            </button>
            <button onclick="syncPortalWithStatus('60')" class="px-2.5 py-1 rounded-lg bg-blue-50 hover:bg-blue-100 text-blue-800 font-bold flex items-center gap-1.5" title="همگام‌سازی بررسی‌نشده (۶۰)">
                <span>بررسی نشده</span><span id="pStatNotReviewed" class="mono">—</span>
            </button>
            <button onclick="syncPortalWithStatus('30')" class="px-2.5 py-1 rounded-lg bg-purple-50 hover:bg-purple-100 text-purple-800 font-bold flex items-center gap-1.5" title="همگام‌سازی در انتظار پاسخ کاربر (۳۰)">
                <span>در انتظار پاسخ کاربر</span><span id="pStatAwaitingUser" class="mono">—</span>
            </button>
            <button onclick="syncPortalWithStatus('40')" class="px-2.5 py-1 rounded-lg bg-amber-50 hover:bg-amber-100 text-amber-800 font-bold flex items-center gap-1.5" title="همگام‌سازی در انتظار تایید (۴۰)">
                <span>در انتظار تایید</span><span id="pStatAwaitingConfirm" class="mono">—</span>
            </button>
            <button onclick="syncPortalWithStatus('50')" class="px-2.5 py-1 rounded-lg bg-lime-50 hover:bg-lime-100 text-lime-800 font-bold flex items-center gap-1.5" title="همگام‌سازی در انتظار تایید نهایی (۵۰)">
                <span>در انتظار تایید نهایی</span><span id="pStatAwaitingFinal" class="mono">—</span>
            </button>
            <button onclick="syncPortalWithStatus('10')" class="px-2.5 py-1 rounded-lg bg-emerald-50 hover:bg-emerald-100 text-emerald-800 font-bold flex items-center gap-1.5" title="همگام‌سازی تایید شده (۱۰)">
                <span>تایید شده</span><span id="pStatApproved" class="mono">—</span>
            </button>
            <button onclick="syncPortalWithStatus('20')" class="px-2.5 py-1 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-800 font-bold flex items-center gap-1.5" title="همگام‌سازی رد شده (۲۰)">
                <span>رد شده</span><span id="pStatRejected" class="mono">—</span>
            </button>''',
                '''            <button data-portal-status="ALL" onclick="syncPortalWithStatus('ALL')" class="portal-stat-btn px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-800 font-bold flex items-center gap-1.5" title="همگام‌سازی جدیدترین رزومه‌ها">
                <span>همه</span><span id="pStatAll" class="mono text-teal-700">—</span>
            </button>
            <button data-portal-status="60" onclick="syncPortalWithStatus('60')" class="portal-stat-btn px-2.5 py-1 rounded-lg bg-blue-50 hover:bg-blue-100 text-blue-800 font-bold flex items-center gap-1.5" title="همگام‌سازی بررسی‌نشده (۶۰)">
                <span>بررسی نشده</span><span id="pStatNotReviewed" class="mono">—</span>
            </button>
            <button data-portal-status="30" onclick="syncPortalWithStatus('30')" class="portal-stat-btn px-2.5 py-1 rounded-lg bg-purple-50 hover:bg-purple-100 text-purple-800 font-bold flex items-center gap-1.5" title="همگام‌سازی در انتظار پاسخ کاربر (۳۰)">
                <span>در انتظار پاسخ کاربر</span><span id="pStatAwaitingUser" class="mono">—</span>
            </button>
            <button data-portal-status="40" onclick="syncPortalWithStatus('40')" class="portal-stat-btn px-2.5 py-1 rounded-lg bg-amber-50 hover:bg-amber-100 text-amber-800 font-bold flex items-center gap-1.5" title="همگام‌سازی در انتظار تایید (۴۰)">
                <span>در انتظار تایید</span><span id="pStatAwaitingConfirm" class="mono">—</span>
            </button>
            <button data-portal-status="50" onclick="syncPortalWithStatus('50')" class="portal-stat-btn px-2.5 py-1 rounded-lg bg-lime-50 hover:bg-lime-100 text-lime-800 font-bold flex items-center gap-1.5" title="همگام‌سازی در انتظار تایید نهایی (۵۰)">
                <span>در انتظار تایید نهایی</span><span id="pStatAwaitingFinal" class="mono">—</span>
            </button>
            <button data-portal-status="10" onclick="syncPortalWithStatus('10')" class="portal-stat-btn px-2.5 py-1 rounded-lg bg-emerald-50 hover:bg-emerald-100 text-emerald-800 font-bold flex items-center gap-1.5" title="همگام‌سازی تایید شده (۱۰)">
                <span>تایید شده</span><span id="pStatApproved" class="mono">—</span>
            </button>
            <button data-portal-status="20" onclick="syncPortalWithStatus('20')" class="portal-stat-btn px-2.5 py-1 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-800 font-bold flex items-center gap-1.5" title="همگام‌سازی رد شده (۲۰)">
                <span>رد شده</span><span id="pStatRejected" class="mono">—</span>
            </button>''',
            ),
            (
                '<select id="filterSiteStatus" onchange="loadCvList()" class="px-2 py-1.5 text-[11px] bg-white border border-slate-300 rounded-lg">',
                '<select id="filterSiteStatus" onchange="onSiteStatusFilterChange(this.value)" class="px-2 py-1.5 text-[11px] bg-white border border-slate-300 rounded-lg">',
            ),
            (
                '''async function syncPortalWithStatus(statusCode = 'AUTO') {
    setActivityState(`🔄 در حال دریافت رزومه‌های زنده از پرتال (وضعیت: ${statusCode})... لطفاً صبر کنید.`, 'در حال همگام‌سازی کارتابل با آمار زنده سایت...', true);
    try {
        showToast(`در حال همگام‌سازی رزومه‌ها از پرتال (وضعیت: ${statusCode})...`);
        const res = await apiFetch(`/api/sync/unreviewed?limit=25&status=${encodeURIComponent(statusCode)}&mirror_portal=true`, { method: 'POST' });
        const syncedCount = res.synced_count ?? res.total_fetched ?? res.count ?? 0;
        document.getElementById('filterSiteStatus').value = (statusCode === 'AUTO' || statusCode === 'ALL') ? '' : statusCode;
        document.getElementById('filterSubStatus').value = '';
        document.getElementById('cvSearchInput').value = '';
        await loadSystemStatus();
        await loadPortalStats();
        await loadCvList();
        setActivityState(`✅ همگام‌سازی با پرتال انجام شد (${syncedCount} مورد دریافت شد).`, 'گام بعدی: یک رزومه از ستون راست انتخاب کنید.', false);
        showToast(`همگام‌سازی انجام شد (${syncedCount} مورد) و کارتابل بروزرسانی شد.`);
    } catch (err) {
        showToast(`خطا در همگام‌سازی: ${err.message}`, true);
    }
}''',
                '''const STATUS_LABELS_FA = {
    'AUTO': 'خودکار (بررسی نشده / جدیدترین)',
    'ALL': 'همه رزومه‌ها',
    '60': 'بررسی نشده (۶۰)',
    '30': 'در انتظار پاسخ کاربر (۳۰)',
    '40': 'در انتظار تایید (۴۰)',
    '50': 'در انتظار تایید نهایی (۵۰)',
    '10': 'تایید شده (۱۰)',
    '20': 'رد شده (۲۰)',
};
let gIsSyncingPortal = false;

function _highlightPortalStatBtn(statusCode) {
    const key = (statusCode === 'AUTO' || statusCode === '' || !statusCode) ? 'ALL' : String(statusCode);
    document.querySelectorAll('.portal-stat-btn').forEach(btn => {
        const isActive = btn.dataset.portalStatus === key;
        btn.classList.toggle('ring-2', isActive);
        btn.classList.toggle('ring-teal-600', isActive);
        btn.classList.toggle('shadow-sm', isActive);
    });
}

async function onSiteStatusFilterChange(val) {
    const target = val ? String(val) : 'ALL';
    await syncPortalWithStatus(target);
}

async function syncPortalWithStatus(statusCode = 'AUTO') {
    if (gIsSyncingPortal) {
        showToast('همگام‌سازی قبلی هنوز در حال دریافت از پرتال است، لطفاً چند ثانیه صبر کنید...');
        return;
    }
    gIsSyncingPortal = true;
    const statusLabel = STATUS_LABELS_FA[String(statusCode)] || `وضعیت ${statusCode}`;
    _highlightPortalStatBtn(statusCode);
    const listBox = document.getElementById('cvListContainer');
    if (listBox) {
        listBox.innerHTML = `
            <div class="p-6 text-center space-y-2.5">
                <div class="inline-block w-6 h-6 border-2 border-teal-600 border-t-transparent rounded-full animate-spin"></div>
                <div class="text-xs font-bold text-slate-700">در حال دریافت رزومه‌های «${escapeHtml(statusLabel)}» از پرتال...</div>
                <div class="text-[11px] text-slate-500">مرتب‌سازی مطابق ترتیب زنده سایت انجام می‌شود؛ لطفاً منتظر بمانید.</div>
            </div>
        `;
    }
    setActivityState(`🔄 در حال دریافت رزومه‌های «${statusLabel}» از پرتال ایران‌اویل‌جاب...`, 'لطفاً صبر کنید؛ اطلاعات زنده از سایت در حال دریافت است.', true);
    try {
        showToast(`در حال دریافت رزومه‌های «${statusLabel}» از پرتال...`);
        const res = await apiFetch(`/api/sync/unreviewed?limit=25&status=${encodeURIComponent(statusCode)}&mirror_portal=true`, { method: 'POST' });
        const syncedCount = res.synced_count ?? res.indexed_count ?? res.total_fetched ?? res.count ?? 0;
        const usedStatus = String(res.status_used || statusCode);
        document.getElementById('filterSiteStatus').value = (statusCode === 'AUTO' || statusCode === 'ALL')
            ? (usedStatus === '60' ? '60' : '')
            : String(statusCode);
        document.getElementById('filterSubStatus').value = '';
        document.getElementById('cvSearchInput').value = '';
        await loadSystemStatus();
        await loadPortalStats();
        await loadCvList();
        setActivityState(`✅ دریافت «${statusLabel}» انجام شد (${syncedCount} رزومه به ترتیب سایت).`, 'گام بعدی: یک رزومه از ستون راست انتخاب کنید.', false);
        showToast(`تعداد ${syncedCount} رزومه از بخش «${statusLabel}» دریافت و به ترتیب سایت نمایش داده شد.`);
    } catch (err) {
        setActivityState(`❌ خطا در دریافت از پرتال: ${err.message}`, 'اتصال اینترنت یا ورود به پرتال را بررسی کنید.', false);
        showToast(`خطا در همگام‌سازی: ${err.message}`, true);
        await loadCvList();
    } finally {
        gIsSyncingPortal = false;
    }
}''',
            ),
            (
                '''        return (
            String(cv.cv_id).includes(q) ||
            (cv.applicant_name || '').toLowerCase().includes(q) ||
            (cv.occupation_title || '').toLowerCase().includes(q)
        );''',
                '''        return (
            String(cv.cv_id).includes(q) ||
            (cv.applicant_name || '').toLowerCase().includes(q) ||
            (cv.occupation_title || '').toLowerCase().includes(q) ||
            (cv.second_occupation_title || '').toLowerCase().includes(q)
        );''',
            ),
            (
                '''                <div class="text-[11px] text-slate-600 truncate mt-0.5">${escapeHtml(cv.occupation_title || '—')}</div>''',
                '''                <div class="text-[11px] text-slate-600 truncate mt-0.5">${escapeHtml(cv.occupation_title || '—')}</div>
                ${cv.second_occupation_title ? `<div class="text-[10px] text-indigo-700 truncate mt-0.5">عنوان دوم: ${escapeHtml(cv.second_occupation_title)}</div>` : ''}''',
            ),
            (
                '''    const secondOccBadge = s.second_occupation_title
        ? `<span class="badge bg-slate-200 text-slate-800">عنوان دوم: ${escapeHtml(s.second_occupation_title)} (قابل ویرایش دستی)</span>`
        : '';''',
                '''    const resolvedSecondOcc = s.second_occupation_title || career.second_occupation_title || '';
    const secondOccBadge = resolvedSecondOcc
        ? `<span class="badge bg-indigo-100 text-indigo-900">عنوان دوم: ${escapeHtml(resolvedSecondOcc)}</span>`
        : `<span class="badge bg-slate-100 text-slate-500">عنوان دوم: ثبت نشده</span>`;''',
            ),
        ],
        "index.html",
    )

    print("\n✅ Wave 7 Hotfix 1 applied successfully!")


if __name__ == "__main__":
    main()