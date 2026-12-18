# -*- mode: python ; coding: utf-8 -*-
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

repo_root = Path(SPECPATH).resolve().parent
migrations = repo_root / "backend" / "app" / "persistence" / "migrations"

datas = [(str(migrations), "backend/app/persistence/migrations")]
binaries = []

# Conda-based Python keeps extension-module DLLs in <base>/Library/bin, which PyInstaller
# does not scan by default; copy the ones needed by _sqlite3/_lzma/_bz2/_ctypes/pyexpat/_ssl.
_conda_bin = Path(sys.base_prefix) / "Library" / "bin"
for _dll in (
    "liblzma.dll",
    "libbz2.dll",
    "ffi.dll",
    "ffi-7.dll",
    "ffi-8.dll",
    "libexpat.dll",
    "sqlite3.dll",
    "libssl-3-x64.dll",
    "libcrypto-3-x64.dll",
):
    _path = _conda_bin / _dll
    if _path.is_file():
        binaries.append((str(_path), "."))
hiddenimports = (
    collect_submodules("backend")
    + collect_submodules("uvicorn")
    + collect_submodules("keyring")
    + collect_submodules("langgraph")
    + collect_submodules("langgraph_checkpoint_sqlite")
    + collect_submodules("langchain_core")
    + collect_submodules("anyio")
)
for package in ("playwright", "pymupdf"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

a = Analysis(
    [str(repo_root / "packaging" / "backend_entry.py")],
    pathex=[str(repo_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "eval",
        "tests",
        "pytest",
        "tkinter",
        "matplotlib",
        "numpy",
        "pandas",
        "IPython",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="applyagent-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="applyagent-backend",
)
