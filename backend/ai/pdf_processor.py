"""
Multi-Page PDF & Vision Processor (Production 1 — v2.1).

Features:
- Integrates `AttachmentGuard` BEFORE deep parsing to reject personal photos,
  insurance screenshots, and corrupt/unrelated attachments.
- Extracts per-page text with explicit `[صفحه N]` markers.
- Renders up to `AI_MAX_VISION_PAGES` (default: 6) pages to PNG base64 images
  for scanned/image-based PDFs (compatible with local Vision models, OpenAI Vision,
  and Antigravity CLI temp-image workflows).
- Preserves backward-compatible `extract_text_and_pages(pdf_path)` signature while
  providing rich `process_pdf(pdf_path, max_pages=...)` metadata.
"""

from __future__ import annotations

import base64
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from backend.ai.attachment_guard import AttachmentGuard
from backend.config import AI_MAX_VISION_PAGES
from backend.schemas.canonical import AttachmentGuardResult

try:
    import fitz  # PyMuPDF
except ImportError:  # pragma: no cover
    fitz = None  # type: ignore


@dataclass
class PdfProcessingResult:
    pdf_path: str
    guard: AttachmentGuardResult
    full_text: str = ""
    page_count: int = 0
    rendered_pages: int = 0
    base64_images: List[str] = field(default_factory=list)
    is_scanned: bool = False
    truncated_pages: int = 0


class PdfProcessor:
    """
    Renders PDF pages (up to `AI_MAX_VISION_PAGES`) to PNG images for Vision models
    and extracts text with per-page headers.
    """

    @staticmethod
    def process_pdf(
        pdf_path: Optional[str],
        original_filename: Optional[str] = None,
        max_vision_pages: Optional[int] = None,
        dpi: int = 150,
    ) -> PdfProcessingResult:
        guard = AttachmentGuard.inspect(pdf_path, original_filename=original_filename)
        if not pdf_path or not os.path.exists(pdf_path):
            return PdfProcessingResult(pdf_path=str(pdf_path or ""), guard=guard)

        if not guard.is_valid_resume:
            return PdfProcessingResult(
                pdf_path=pdf_path,
                guard=guard,
                page_count=guard.page_count,
                is_scanned=(guard.attachment_kind == "scanned_resume_pdf"),
            )

        if fitz is None:
            raise RuntimeError("PyMuPDF (fitz) is not installed; cannot process PDF files.")

        limit_pages = max(1, int(max_vision_pages or AI_MAX_VISION_PAGES or 6))
        doc = fitz.open(pdf_path)
        full_text_parts: List[str] = []
        base64_images: List[str] = []
        total_chars = 0
        page_count = len(doc)

        try:
            for page_idx in range(page_count):
                page = doc[page_idx]
                page_text = (page.get_text("text") or "").strip()
                total_chars += len(page_text)
                full_text_parts.append(f"--- [صفحه {page_idx + 1}] ---\n{page_text}")

                if page_idx < limit_pages:
                    pix = page.get_pixmap(dpi=dpi)
                    img_bytes = pix.tobytes("png")
                    base64_images.append(base64.b64encode(img_bytes).decode("ascii"))
        finally:
            doc.close()

        is_scanned = (total_chars < 120) or guard.requires_vision
        truncated = max(0, page_count - len(base64_images))

        return PdfProcessingResult(
            pdf_path=pdf_path,
            guard=guard,
            full_text="\n\n".join(full_text_parts),
            page_count=page_count,
            rendered_pages=len(base64_images),
            base64_images=base64_images,
            is_scanned=is_scanned,
            truncated_pages=truncated,
        )

    @staticmethod
    def extract_text_and_pages(
        pdf_path: str,
        max_vision_pages: Optional[int] = None,
        dpi: int = 150,
    ) -> Tuple[str, List[str], int]:
        """
        Backward-compatible helper returning `(full_text, base64_images, page_count)`.
        Caps rendered Vision images at `AI_MAX_VISION_PAGES` (default: 6).
        """
        if not os.path.exists(pdf_path):
            raise FileNotFoundError(f"PDF file not found: {pdf_path}")

        if fitz is None:
            raise RuntimeError("PyMuPDF (fitz) is not installed; cannot process PDF files.")

        limit_pages = max(1, int(max_vision_pages or AI_MAX_VISION_PAGES or 6))
        doc = fitz.open(pdf_path)
        full_text_list: List[str] = []
        base64_images: List[str] = []
        page_count = len(doc)

        try:
            for page_idx in range(page_count):
                page = doc[page_idx]
                page_text = (page.get_text("text") or "").strip()
                full_text_list.append(f"--- [صفحه {page_idx + 1}] ---\n{page_text}")

                if page_idx < limit_pages:
                    pix = page.get_pixmap(dpi=dpi)
                    img_bytes = pix.tobytes("png")
                    base64_images.append(base64.b64encode(img_bytes).decode("ascii"))
        finally:
            doc.close()

        return "\n\n".join(full_text_list), base64_images, page_count

    @staticmethod
    def save_base64_pages_to_temp_files(base64_images: List[str], prefix: str = "cv_page_") -> List[Path]:
        """
        Writes base64 PNG pages into temporary files for CLI Vision backends (e.g., Antigravity CLI).
        Caller is responsible for cleaning up the returned temporary files.
        """
        temp_paths: List[Path] = []
        temp_dir = Path(tempfile.mkdtemp(prefix="ioj_vision_"))
        for idx, b64_img in enumerate(base64_images, start=1):
            img_path = temp_dir / f"{prefix}{idx:02d}.png"
            img_path.write_bytes(base64.b64decode(b64_img))
            temp_paths.append(img_path)
        return temp_paths
