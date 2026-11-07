import os
from pathlib import Path
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from backend.config import SYNTHETIC_DIR

class ToySeeder:
    """
    Generates synthetic mock PDF CVs and coordinates sandbox seeding.
    """
    @staticmethod
    def generate_synthetic_pdfs() -> tuple[Path, Path]:
        os.makedirs(SYNTHETIC_DIR, exist_ok=True)
        pdf1_path = SYNTHETIC_DIR / "toy_applicant_1_complete.pdf"
        pdf2_path = SYNTHETIC_DIR / "toy_applicant_2_conflict.pdf"

        # Generate Toy CV 1: Complete Drilling Engineer
        c1 = canvas.Canvas(str(pdf1_path), pagesize=letter)
        c1.setTitle("Curriculum Vitae - Ali Rezai")
        c1.setFont("Helvetica-Bold", 18)
        c1.drawString(50, 750, "Ali Rezai - Senior Drilling Fluids Specialist")
        c1.setFont("Helvetica", 11)
        c1.drawString(50, 720, "Mobile: 09121112233 | Email: ali.rezai.test@example.com | Location: Ahvaz, Khuzestan")
        c1.line(50, 710, 550, 710)
        
        c1.setFont("Helvetica-Bold", 13)
        c1.drawString(50, 680, "Education:")
        c1.setFont("Helvetica", 11)
        c1.drawString(60, 660, "- M.Sc. in Petroleum Drilling Engineering, University of Tehran (2014 - 2016)")
        c1.drawString(60, 640, "- B.Sc. in Chemical Engineering, Sharif University of Technology (2010 - 2014)")

        c1.setFont("Helvetica-Bold", 13)
        c1.drawString(50, 600, "Work Experience (Total: 8 Years):")
        c1.setFont("Helvetica", 11)
        c1.drawString(60, 580, "- Senior Mud Engineer at Kish Offshore Drilling Co. (2019 - Present, 5 Years)")
        c1.drawString(80, 565, "  Specialized in WBM/OBM formulations, high-density fluids, offshore rigs.")
        c1.drawString(60, 545, "- Field Drilling Specialist at Petro Sina Arya (2016 - 2019, 3 Years)")
        c1.drawString(80, 530, "  Managed well acidizing, flowback operations and well testing.")

        c1.setFont("Helvetica-Bold", 13)
        c1.drawString(50, 490, "Technical Skills & Software:")
        c1.setFont("Helvetica", 11)
        c1.drawString(60, 470, "- Software: PROSPER, PIPESIM, Eclipse, Petrel")
        c1.drawString(60, 450, "- Certifications: BOSIET Offshore Safety, IWCF Level 4 Well Control")
        c1.drawString(60, 430, "- Languages: Persian (Native), English (Fluent)")
        c1.save()

        # Generate Toy CV 2: Conflict Scenario (Chemical Process Engineer)
        c2 = canvas.Canvas(str(pdf2_path), pagesize=letter)
        c2.setTitle("Curriculum Vitae - Reza Moradi")
        c2.setFont("Helvetica-Bold", 18)
        c2.drawString(50, 750, "Reza Moradi - Petrochemical Process Supervisor")
        c2.setFont("Helvetica", 11)
        c2.drawString(50, 720, "Mobile: 09124445566 | Email: reza.moradi.test@example.com | Location: Tehran")
        c2.line(50, 710, 550, 710)

        c2.setFont("Helvetica-Bold", 13)
        c2.drawString(50, 680, "Education:")
        c2.setFont("Helvetica", 11)
        c2.drawString(60, 660, "- Ph.D. in Chemical Engineering, Amirkabir University of Technology (2018 - 2022)")
        c2.drawString(60, 640, "- B.Sc. in Applied Chemistry (2014 - 2018)")

        c2.setFont("Helvetica-Bold", 13)
        c2.drawString(50, 600, "Work Experience (Total: 6 Years):")
        c2.setFont("Helvetica", 11)
        c2.drawString(60, 580, "- Process Lead at Asaluyeh Petrochemical Complex (2020 - Present, 4 Years)")
        c2.drawString(60, 560, "- Junior Plant Engineer at Jam Polypropylene (2018 - 2020, 2 Years)")

        c2.setFont("Helvetica-Bold", 13)
        c2.drawString(50, 520, "Discrepancy Testing Notes:")
        c2.setFont("Helvetica", 11)
        c2.drawString(60, 500, "- Site Form Degree registered as 'Bachelor', PDF states 'Ph.D.'")
        c2.drawString(60, 480, "- Site Experience registered as '2 Years', PDF states '6 Years'")
        c2.save()

        return pdf1_path, pdf2_path
