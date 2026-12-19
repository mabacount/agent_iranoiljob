"""
Specialized Oil, Gas, Petrochemical & Rig Bilingual Glossary (v2.1 — POL-CND-06).

- Translates English rig & oilfield job titles/terms into accurate Iranian oilfield Persian
  (e.g. `Roughneck` -> `سکوبان`, `Derrickman` -> `دکل‌بان`, `Roustabout` -> `واشکول`).
- Preserves English names of specialized software, standards, certifications, and acronyms
  (HYSYS, PDMS, Petrel, API, ASME, ISO, IWCF, BOSIET, HSE, EPC, PMO, QA/QC).
"""

from __future__ import annotations

import re
from typing import Dict, List, Set

# Canonical English -> Iranian Oilfield Persian dictionary
OILFIELD_TERM_MAP: Dict[str, str] = {
    # Rig Career Ladder (واشکول -> سکوبان -> دکل‌بان -> کمک‌حفار -> حفار)
    "roustabout": "واشکول",
    "floorhand": "سکوبان",
    "floorman": "سکوبان",
    "roughneck": "سکوبان",
    "derrickman": "دکل‌بان",
    "derrickhand": "دکل‌بان",
    "assistant driller": "کمک‌حفار",
    "driller": "حفار",
    "night toolpusher": "رئیس دستگاه شب",
    "toolpusher": "رئیس دستگاه حفاری",
    "rig manager": "مدیر دکل",
    "rig superintendent": "رئیس عملیات دکل",
    "company man": "کمپانی‌من (نماینده کارفرما)",
    "drilling supervisor": "سوپروایزر حفاری",
    "wellsite supervisor": "سوپروایزر سرچاهی",
    # Mud, Well & Subsurface Operations
    "mud engineer": "مهندس سیالات حفاری",
    "mud logger": "مادلاگر (ثبت‌کننده گل حفاری)",
    "cementing engineer": "مهندس سیمانکاری چاه",
    "directional driller": "حفار جهت‌دار",
    "mwd engineer": "مهندس MWD",
    "lwd engineer": "مهندس LWD",
    "wireline engineer": "مهندس وایرلاین",
    "slickline operator": "اپراتور اسلیک‌لاین",
    "coiled tubing": "لوله مغزی سیار (Coiled Tubing)",
    "workover": "تعمیرات چاه (Workover)",
    "wellhead": "سرچاهی (Wellhead)",
    "well testing": "آزمایش چاه (Well Testing)",
    "reservoir engineer": "مهندس مخزن",
    "production engineer": "مهندس بهره‌برداری",
    "petrophysicist": "پتروفیزیکدان",
    "completion engineer": "مهندس تکمیل چاه",
    # Refinery, Petrochemical & EPC
    "process engineer": "مهندس فرآیند",
    "piping engineer": "مهندس پایپینگ",
    "rotating equipment": "تجهیزات دوار",
    "static equipment": "تجهیزات ثابت",
    "instrumentation engineer": "مهندس ابزاردقیق",
    "electrical engineer": "مهندس برق",
    "welding inspector": "بازرس جوش",
    "coating inspector": "بازرس رنگ و پوشش",
    "project control": "کنترل پروژه",
    "planning engineer": "مهندس برنامه‌ریزی و کنترل پروژه",
    "procurement engineer": "مهندس تدارکات و خرید",
    "commissioning engineer": "مهندس راه‌اندازی (Commissioning)",
    "pre-commissioning": "پیش‌راه‌اندازی (Pre-Commissioning)",
    "safety officer": "افسر ایمنی (HSE)",
    "hse officer": "کارشناس HSE",
    "hse supervisor": "سرپرست HSE",
    "medic": "بهیار / پزشک سر دکل",
    "radio operator": "رادیومن (اپراتور بی‌سیم دکل)",
    "motorman": "موتورمن دکل",
    "crane operator": "اپراتور جرثقیل",
}

# English software, standards, certifications & acronyms that MUST remain in English
PROTECTED_ENGLISH_TERMS: Set[str] = {
    # Software
    "HYSYS", "Aspen HYSYS", "Aspen Plus", "PDMS", "AVEVA E3D", "E3D", "SP3D",
    "Petrel", "Eclipse", "CMG", "OLGA", "PIPESIM", "PROSPER", "MBAL", "GAP",
    "CAESAR II", "PV Elite", "AutoCAD", "SolidWorks", "ANSYS", "ETABS", "SAFE",
    "Primavera P6", "P6", "MS Project", "MATLAB", "Python", "Power BI", "SAP",
    # Standards & Certifications
    "API", "ASME", "ASTM", "ISO", "IEC", "NFPA", "NACE", "AWS", "IPS",
    "IWCF", "IADC", "BOSIET", "FOET", "HUET", "NEBOSH", "IOSH", "OSHA",
    "CSWIP", "BGAS", "ASNT", "NDT", "PMP",
    # Acronyms & Engineering Terms
    "HSE", "EPC", "EPCM", "PMO", "QA/QC", "QC", "QA", "P&ID", "PFD", "HAZOP",
    "HAZID", "SIL", "LOPA", "DCS", "PLC", "SCADA", "ESD", "F&G", "HVAC",
    "BOP", "MWD", "LWD", "ESP", "SRP", "EOR", "IOR", "LNG", "LPG", "NGL", "GTL",
    "NIOC", "NIDC", "NIOEC", "POGC", "IOOC", "NISOC", "NPC",
}


def find_glossary_matches(text: str) -> Dict[str, str]:
    """Returns matched English oilfield terms and their exact Iranian oilfield Persian translations."""
    if not text:
        return {}
    low = text.lower()
    matches: Dict[str, str] = {}
    # Longest phrases first to avoid partial shadowing (e.g. "assistant driller" before "driller")
    for eng in sorted(OILFIELD_TERM_MAP.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(eng)}\b", low):
            matches[eng] = OILFIELD_TERM_MAP[eng]
    return matches


def find_protected_terms(text: str) -> List[str]:
    """Returns English technical software/standards/acronyms found in text that must be preserved."""
    if not text:
        return []
    found: List[str] = []
    for term in sorted(PROTECTED_ENGLISH_TERMS, key=len, reverse=True):
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", text, flags=re.IGNORECASE):
            found.append(term)
    return found


def translate_known_title(title: str) -> str:
    """Applies exact dictionary translation for a standalone English oilfield job title."""
    if not title:
        return title
    low = title.strip().lower()
    if low in OILFIELD_TERM_MAP:
        return OILFIELD_TERM_MAP[low]
    return title


def build_glossary_prompt_block(sample_text: str = "") -> str:
    """Builds a compact bilingual glossary instruction block for LLM prompts."""
    matched = find_glossary_matches(sample_text) if sample_text else {}
    protected = find_protected_terms(sample_text) if sample_text else []

    core_pairs = {
        "Roustabout": "واشکول",
        "Roughneck": "سکوبان",
        "Derrickman": "دکل‌بان",
        "Assistant Driller": "کمک‌حفار",
        "Driller": "حفار",
        "Toolpusher": "رئیس دستگاه حفاری",
        "Company Man": "کمپانی‌من",
    }
    for k, v in matched.items():
        core_pairs[k] = v

    pairs_str = " | ".join(f"{k} -> {v}" for k, v in core_pairs.items())
    prot_sample = protected if protected else ["HYSYS", "PDMS", "Petrel", "API", "ASME", "IWCF", "BOSIET", "HSE", "EPC", "QA/QC"]
    prot_str = ", ".join(prot_sample[:20])

    return (
        "=== واژه‌نامه تخصصی صنعت نفت و دکل (POL-CND-06) ===\n"
        f"- معادل‌های الزامی ترجمه: {pairs_str}\n"
        f"- نرم‌افزارها، استانداردها و مخفف‌هایی که باید عیناً به انگلیسی حفظ شوند: {prot_str}"
    )
