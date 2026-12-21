# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller Spec for IranOilJob CV Copilot (Wave 12 — Production Windows App).
Builds a fast, antivirus-friendly `--onedir` desktop bundle with `--noconsole` (PyWebView2).
"""

from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

hidden_imports = (
    collect_submodules("uvicorn")
    + collect_submodules("backend")
    + [
        "fastapi",
        "starlette",
        "pydantic",
        "pydantic_core",
        "sqlalchemy",
        "sqlalchemy.dialects.sqlite",
        "pypdf",
        "fitz",
        "webview",
        "cryptography",
        "keyring",
        "keyring.backends.Windows",
        "dotenv",
        "requests",
        "PIL",
    ]
)

datas = [
    ("frontend", "frontend"),
    ("vault/policy/seed_policies.json", "vault/policy"),
]

a = Analysis(
    ["desktop_app.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "playwright",
        "matplotlib",
        "IPython",
        "notebook",
        "jupyter",
        "tkinter",
        "scipy",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="IranOilJob-CV-Copilot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="IranOilJob-CV-Copilot",
)
