import os
import base64
from typing import List, Dict, Any, Tuple
import fitz  # PyMuPDF

class PdfProcessor:
    """
    Renders PDF pages to high-resolution images for vision models
    and extracts text with bounding metadata.
    """
    @staticmethod
    def extract_text_and_pages(pdf_path: str) -> Tuple[str, List[str], int]:
        """
        Extracts combined text and base64-encoded PNG images for each page.
        Returns: (full_text, list_of_base64_images, page_count)
        """
        if not os.path.exists(pdf_path):
            raise FileNotFoundError(f"PDF file not found: {pdf_path}")

        doc = fitz.open(pdf_path)
        full_text_list = []
        base64_images = []

        for page_idx in range(len(doc)):
            page = doc[page_idx]
            page_text = page.get_text()
            full_text_list.append(f"--- [صفحه {page_idx + 1}] ---\n{page_text}")

            # Render page to pixmap (image)
            pix = page.get_pixmap(dpi=150)
            img_bytes = pix.tobytes("png")
            b64_str = base64.b64encode(img_bytes).decode("utf-8")
            base64_images.append(b64_str)

        page_count = len(doc)
        doc.close()
        return "\n\n".join(full_text_list), base64_images, page_count
