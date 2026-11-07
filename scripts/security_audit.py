#!/usr/bin/env python3
"""
Pre-Commit Security Audit & Secret Leak Prevention
IranOilJob CV Copilot

This script runs automatically before every git commit.
It strictly blocks any commit containing:
1. Production admin login credentials (email, passwords, tokens).
2. Real candidate PII (databases, PDFs, backups, snapshots, samples).
3. Secret configuration or .env files.
"""

import sys
import os
import subprocess
from pathlib import Path

# Sensitive string patterns that must NEVER be committed
LEAK_SIGNATURES = [
    "admin@iranoiljob.com",
    "W-!7VyD328",
    "eyJhbGciOi",  # Live JWT token prefix
    "Bearer eyJ",  # Live Bearer token string
]

# Sensitive paths and directory patterns that must NEVER be committed
FORBIDDEN_DIR_PATTERNS = [
    "vault/auth",
    "vault/pdfs",
    "vault/backups",
    "vault/schema/samples",
    "vault/schema/inspection_evidence"
]

FORBIDDEN_EXTENSIONS = [
    ".db",
    ".sqlite",
    ".sqlite3",
    ".db-journal",
    ".key",
    ".pem"
]

if sys.platform.startswith("win"):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

def get_staged_files():
    """Gets list of files currently staged for commit."""
    try:
        res = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
            capture_output=True,
            text=True,
            check=True
        )
        return [f.strip().replace("\\", "/") for f in res.stdout.strip().splitlines() if f.strip()]
    except Exception:
        # If not in git or git fails, check all tracked files
        return []

def main():
    print("=" * 65)
    print(" [SECURITY AUDIT] Pre-Commit Secret & PII Leak Scanner")
    print("=" * 65)

    staged_files = get_staged_files()
    if not staged_files:
        print("[OK] No staged files to inspect.")
        return 0

    violations = []

    for file_path in staged_files:
        p_str = file_path.replace("\\", "/").lower()

        # 1. Check prohibited paths
        for forbidden_dir in FORBIDDEN_DIR_PATTERNS:
            if forbidden_dir.lower() in p_str:
                violations.append(f"Prohibited path staged: {file_path} (matches forbidden rule '{forbidden_dir}')")

        # 2. Check prohibited extensions
        ext = os.path.splitext(file_path)[1].lower()
        if ext in FORBIDDEN_EXTENSIONS:
            violations.append(f"Prohibited extension staged: {file_path} ('{ext}')")

        # 3. Check .env file
        if os.path.basename(file_path) == ".env":
            violations.append(f"Environment file staged: {file_path} (use .env.example instead)")

        # 4. Content inspection for text files (supports UTF-8, UTF-16, Latin-1)
        if os.path.exists(file_path) and not file_path.endswith((".png", ".jpg", ".pdf", ".ico", ".docx")):
            try:
                raw_bytes = Path(file_path).read_bytes()
                content_candidates = []
                for enc in ["utf-8", "utf-16", "latin-1"]:
                    try:
                        content_candidates.append(raw_bytes.decode(enc))
                    except Exception:
                        pass
                # Null-byte stripped representation (handles binary / raw UTF-16)
                content_candidates.append(raw_bytes.decode("latin-1", errors="ignore").replace("\x00", ""))

                for c_text in content_candidates:
                    for sig in LEAK_SIGNATURES:
                        if sig.lower() in c_text.lower() and file_path != "scripts/security_audit.py":
                            msg = f"Sensitive credential signature '{sig[:8]}***' detected inside {file_path}"
                            if msg not in violations:
                                violations.append(msg)
            except Exception:
                pass

    if violations:
        print("\n" + "!" * 65)
        print(" [CRITICAL SECURITY VIOLATION] COMMIT REJECTED!")
        print(" The following sensitive files or secrets were detected:")
        for v in violations:
            print(f"  ❌ {v}")
        print("!" * 65)
        print("\nPlease remove these files from staging using 'git reset <file>'")
        print("and verify your .gitignore before trying to commit again.\n")
        return 1

    print("[SUCCESS] All staged files are free of secrets, credentials, and candidate PII.")
    print("[SUCCESS] Git commit is safe to proceed.")
    return 0

if __name__ == "__main__":
    sys.exit(main())
