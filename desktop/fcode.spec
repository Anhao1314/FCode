# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the FCode desktop bundle.

The runtime and console are staged into ``_stage/repo`` and shipped as data:
the app imports the Python package from that read-only copy at run time, so the
zero-dependency runtime keeps working without being frozen module-by-module.
"""
import shutil
import sys
from pathlib import Path

DESKTOP = Path(SPECPATH).resolve()
ROOT = DESKTOP.parent
STAGE = DESKTOP / "_stage"

if STAGE.exists():
    shutil.rmtree(STAGE)

sys.path[:0] = [str(DESKTOP), str(ROOT / "flowcredit" / "viewer")]
from bundle_assets import stage_repo, stdlib_imports, windows_version
from runtime_identity import numeric_version, read_product_version

repo = STAGE / "repo"
stage_repo(ROOT, repo)
version = read_product_version(repo)
numeric = numeric_version(version)
if not numeric:
    raise ValueError("Missing or invalid flowagent.__version__")
win_meta = {}
if sys.platform == "win32":
    resource = STAGE / "version.txt"
    resource.write_text(windows_version(version), encoding="utf-8")
    win_meta["version"] = str(resource)

a = Analysis(
    [str(DESKTOP / "app.py")],
    pathex=[str(DESKTOP)],
    binaries=[],
    datas=[(str(STAGE / "repo"), "repo")],
    hiddenimports=stdlib_imports(repo) + (["webview.platforms.cocoa"] if sys.platform == "darwin" else []),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="FCode",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    **win_meta,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="FCode")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="FCode.app",
        icon=None,
        bundle_identifier="com.flowcredit.fcode",
        info_plist={
            "CFBundleName": "FCode",
            "CFBundleDisplayName": "FCode",
            "CFBundleShortVersionString": numeric,
            "CFBundleVersion": numeric,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
        },
    )
