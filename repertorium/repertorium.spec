# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

root = Path(SPECPATH).parent
pkg = root / "repertorium"

a = Analysis(
    [str(root / "repertorium_app.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[
        (str(pkg / "web"), "repertorium/web"),
        (str(pkg / "tools"), "repertorium/tools"),
        (str(pkg / "fixtures"), "repertorium/fixtures"),
    ],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "_tkinter", "unittest", "doctest", "pydoc", "pydoc_data", "pdb",
        "setuptools", "pkg_resources", "pip", "wheel", "distutils", "lib2to3",
        "ensurepip", "idlelib", "turtle", "xmlrpc", "ftplib", "imaplib", "poplib",
        "smtplib", "telnetlib", "multiprocessing", "concurrent", "asyncio", "venv",
        "sqlite3.test", "test",
        # Loopback HTTP never uses TLS. hashlib falls back to the bundled built-in
        # SHA implementations, avoiding ~6 MB of OpenSSL DLLs and modules.
        "ssl", "_ssl", "_hashlib",
        # Optional event-log handler dependencies from pywin32.
        "win32evtlog", "win32evtlogutil", "win32api", "pywintypes", "pythoncom",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Repertorium",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[str(pkg / "web" / "favicon.ico")],
)
