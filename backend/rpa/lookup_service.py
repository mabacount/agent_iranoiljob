"""
Local cached Lookup Service with Dirty Lookup Guard for iranoiljob.com (Audit Bug #21 fix).

Maintains two layers:
- Raw cache: preserves all lookup rows so legacy IDs on existing resumes remain translatable.
- Clean write/suggestion index: strictly filters out polluted/user-submitted rows
  (`isEnabled == True`, `isTemp == False`, `occupationCategoryRefId != 0`, non-garbage titles).
"""

from __future__ import annotations

import json
import re
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.config import LOOKUPS_CACHE_DIR
from backend.rpa.api_client import IranOilJobApiClient
from backend.schemas.canonical import JOB_POSITION_TYPE_LABELS_FA
from backend.security.system_logger import SystemLogger

CACHE_TTL_SECONDS = 24 * 3600

KNOWN_POLLUTED_TITLES = {
    "تکمیل میکند",
    "اسید",
    "کاگر ساده",
    "صثب",
    "قب3",
    "تست",
    "test",
    "none",
    "null",
    "-",
}


def _normalize_fa(text: str) -> str:
    if not text:
        return ""
    s = str(text).strip().lower()
    s = s.replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ")
    s = re.sub(r"\s+", " ", s)
    return s


def _is_clean_title(title: Optional[str]) -> bool:
    if not title:
        return False
    norm = _normalize_fa(title)
    if len(norm) < 2:
        return False
    if norm in KNOWN_POLLUTED_TITLES:
        return False
    # Reject pure digits or punctuation-only garbage
    if re.fullmatch(r"[\d\s\-_./\\]+", norm):
        return False
    return True


class LookupService:
    """Singleton-friendly lookup cache for States, Cities, Occupations, Majors, PositionTypes, Universities."""

    _instance: Optional["LookupService"] = None

    def __init__(self, api_client: Optional[IranOilJobApiClient] = None, cache_dir: Path = LOOKUPS_CACHE_DIR):
        self.api_client = api_client or IranOilJobApiClient()
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self.states_raw: List[Dict[str, Any]] = []
        self.cities_by_state: Dict[int, List[Dict[str, Any]]] = {}
        self.position_types_raw: List[Dict[str, Any]] = []
        self.occupations_raw: List[Dict[str, Any]] = []
        self.occupations_clean: List[Dict[str, Any]] = []
        self.majors_raw: List[Dict[str, Any]] = []
        self.majors_clean: List[Dict[str, Any]] = []
        self._university_cache: Dict[str, List[Dict[str, Any]]] = {}
        self._warmed_up: bool = False

    @classmethod
    def get_instance(cls) -> "LookupService":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ------------------------------------------------------------------
    # Disk Cache Helpers
    # ------------------------------------------------------------------
    def _cache_path(self, name: str) -> Path:
        return self.cache_dir / f"{name}.json"

    def _load_disk_cache(self, name: str) -> Optional[Any]:
        path = self._cache_path(name)
        if not path.exists():
            return None
        try:
            age = time.time() - path.stat().st_mtime
            if age > CACHE_TTL_SECONDS:
                return None
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _save_disk_cache(self, name: str, data: Any) -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._cache_path(name).write_text(
                json.dumps(data, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Warm-Up & Dirty Lookup Filtering
    # ------------------------------------------------------------------
    def warm_up_lookups(self, force_refresh: bool = False) -> Dict[str, int]:
        """Loads core lookup tables from disk cache or live API and builds clean write indexes."""
        self.states_raw = self._fetch_or_cache("states", self.api_client.get_all_states, force_refresh)
        self.position_types_raw = self._fetch_or_cache(
            "job_position_types", self.api_client.get_job_position_types, force_refresh
        )
        self.occupations_raw = self._fetch_or_cache("occupations", self.api_client.get_occupations, force_refresh)
        self.majors_raw = self._fetch_or_cache("majors", self.api_client.get_majors, force_refresh)

        self.occupations_clean = self._filter_clean_occupations(self.occupations_raw)
        self.majors_clean = self._filter_clean_majors(self.majors_raw)
        self._warmed_up = True

        stats = {
            "states": len(self.states_raw),
            "position_types": len(self.position_types_raw),
            "occupations_raw": len(self.occupations_raw),
            "occupations_clean": len(self.occupations_clean),
            "majors_raw": len(self.majors_raw),
            "majors_clean": len(self.majors_clean),
        }
        SystemLogger.info(
            f"جداول مرجع بارگذاری شدند (مشاغل سالم: {stats['occupations_clean']}/{stats['occupations_raw']}، "
            f"رشته‌های سالم: {stats['majors_clean']}/{stats['majors_raw']}).",
            module="LOOKUP",
        )
        return stats

    def _fetch_or_cache(self, cache_name: str, fetcher, force_refresh: bool) -> List[Dict[str, Any]]:
        if not force_refresh:
            cached = self._load_disk_cache(cache_name)
            if isinstance(cached, list) and cached:
                return cached
        try:
            fresh = fetcher()
            if isinstance(fresh, list) and fresh:
                self._save_disk_cache(cache_name, fresh)
                return fresh
        except Exception as exc:
            SystemLogger.warning(f"خطا در دریافت جدول مرجع `{cache_name}`: {exc}", module="LOOKUP")
        # Fallback to stale disk cache if live API is temporarily unreachable
        path = self._cache_path(cache_name)
        if path.exists():
            try:
                stale = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(stale, list):
                    return stale
            except Exception:
                pass
        return []

    @staticmethod
    def _filter_clean_occupations(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        clean: List[Dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("isEnabled") is False:
                continue
            if row.get("isTemp") is True:
                continue
            cat_id = row.get("occupationCategoryRefId")
            if cat_id is not None and int(cat_id) == 0:
                continue
            if not _is_clean_title(row.get("title")):
                continue
            clean.append(row)
        return clean

    @staticmethod
    def _filter_clean_majors(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        clean: List[Dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("isEnabled") is False:
                continue
            if row.get("isTemp") is True:
                continue
            if not _is_clean_title(row.get("title")):
                continue
            clean.append(row)
        return clean

    # ------------------------------------------------------------------
    # Lazy Lookups (Cities & Universities)
    # ------------------------------------------------------------------
    def get_cities_for_state(self, state_id: int) -> List[Dict[str, Any]]:
        sid = int(state_id)
        if sid in self.cities_by_state:
            return self.cities_by_state[sid]
        rows = self._fetch_or_cache(
            f"cities_state_{sid}",
            lambda: self.api_client.get_cities_by_state(sid),
            force_refresh=False,
        )
        self.cities_by_state[sid] = rows
        return rows

    def search_universities(self, query: str) -> List[Dict[str, Any]]:
        norm_q = _normalize_fa(query)
        if not norm_q:
            return []
        if norm_q in self._university_cache:
            return self._university_cache[norm_q]
        try:
            rows = self.api_client.search_universities(query.strip())
            clean = [
                r for r in rows
                if isinstance(r, dict)
                and r.get("isEnabled", True) is not False
                and r.get("isTemp", False) is not True
                and _is_clean_title(r.get("title"))
            ]
            self._university_cache[norm_q] = clean
            return clean
        except Exception:
            return []

    # ------------------------------------------------------------------
    # Safe Resolvers & Dirty Checkers
    # ------------------------------------------------------------------
    def is_clean_occupation_id(self, occupation_id: Optional[int]) -> bool:
        if occupation_id is None:
            return False
        oid = int(occupation_id)
        if not self.occupations_clean:
            return True  # Lookups not loaded yet; avoid false-positive failures
        return any(int(r.get("id", -1)) == oid for r in self.occupations_clean)

    def resolve_occupation(self, title: Optional[str], min_ratio: float = 0.78) -> Optional[Dict[str, Any]]:
        """Matches a job title strictly against the CLEAN occupation index."""
        if not title or not self.occupations_clean:
            return None
        target = _normalize_fa(title)
        best_item: Optional[Dict[str, Any]] = None
        best_score = 0.0
        for row in self.occupations_clean:
            cand = _normalize_fa(row.get("title", ""))
            if cand == target:
                return {"id": int(row["id"]), "title": row["title"], "score": 1.0}
            ratio = SequenceMatcher(None, target, cand).ratio()
            if ratio > best_score:
                best_score = ratio
                best_item = row
        if best_item and best_score >= min_ratio:
            return {"id": int(best_item["id"]), "title": best_item["title"], "score": round(best_score, 3)}
        return None

    def search_clean_occupations(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        norm_q = _normalize_fa(query)
        if not norm_q:
            return [{"id": int(r["id"]), "title": r["title"]} for r in self.occupations_clean[:limit]]
        matches = [
            {"id": int(r["id"]), "title": r["title"]}
            for r in self.occupations_clean
            if norm_q in _normalize_fa(r.get("title", ""))
        ]
        return matches[:limit]

    def resolve_major(
        self,
        title: Optional[str],
        edu_level: Optional[int] = None,
        min_ratio: float = 0.78,
    ) -> Optional[Dict[str, Any]]:
        if not title or not self.majors_clean:
            return None
        target = _normalize_fa(title)
        pool = self.majors_clean
        if edu_level is not None:
            filtered = [r for r in pool if r.get("eduLevel") == int(edu_level)]
            if filtered:
                pool = filtered
        best_item: Optional[Dict[str, Any]] = None
        best_score = 0.0
        for row in pool:
            cand = _normalize_fa(row.get("title", ""))
            if cand == target:
                return {"id": int(row["id"]), "title": row["title"], "eduLevel": row.get("eduLevel"), "score": 1.0}
            ratio = SequenceMatcher(None, target, cand).ratio()
            if ratio > best_score:
                best_score = ratio
                best_item = row
        if best_item and best_score >= min_ratio:
            return {
                "id": int(best_item["id"]),
                "title": best_item["title"],
                "eduLevel": best_item.get("eduLevel"),
                "score": round(best_score, 3),
            }
        return None

    def resolve_state_city(
        self,
        state_title: Optional[str],
        city_title: Optional[str] = None,
    ) -> Tuple[Optional[int], Optional[int]]:
        state_id: Optional[int] = None
        city_id: Optional[int] = None

        if state_title and self.states_raw:
            norm_s = _normalize_fa(state_title)
            for st in self.states_raw:
                if st.get("isEnabled") is False:
                    continue
                if _normalize_fa(st.get("title", "")) == norm_s or norm_s in _normalize_fa(st.get("title", "")):
                    state_id = int(st["id"])
                    break

        if state_id and city_title:
            cities = self.get_cities_for_state(state_id)
            norm_c = _normalize_fa(city_title)
            for ct in cities:
                if ct.get("isEnabled") is False:
                    continue
                if _normalize_fa(ct.get("title", "")) == norm_c or norm_c in _normalize_fa(ct.get("title", "")):
                    city_id = int(ct["id"])
                    break

        return state_id, city_id

    def resolve_position_type(self, title_or_id: Any) -> Optional[int]:
        if title_or_id is None:
            return None
        try:
            as_int = int(title_or_id)
            if as_int in JOB_POSITION_TYPE_LABELS_FA:
                return as_int
        except (TypeError, ValueError):
            pass

        norm = _normalize_fa(str(title_or_id))
        for pid, label in JOB_POSITION_TYPE_LABELS_FA.items():
            if _normalize_fa(label) == norm:
                return pid
        for row in self.position_types_raw:
            if _normalize_fa(row.get("title", "")) == norm:
                return int(row["id"])
        return None
