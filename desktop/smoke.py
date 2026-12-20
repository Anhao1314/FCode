"""Run the built desktop shell in a clean profile, not the checkout server."""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "flowcredit/viewer"))
from runtime_identity import numeric_version, read_product_version


def main() -> None:
    version = read_product_version(ROOT)
    dist = ROOT / "desktop/dist"
    if sys.platform == "darwin":
        contents = dist / "FCode.app/Contents"
        exe = contents / "MacOS/FCode"
        info = plistlib.loads((contents / "Info.plist").read_bytes())
        for key in ("CFBundleVersion", "CFBundleShortVersionString"):
            if info[key] != numeric_version(version):
                raise RuntimeError(f"version mismatch in {key}")
    elif sys.platform == "win32":
        exe = dist / "FCode/FCode.exe"
        resource = subprocess.check_output([
            "powershell", "-NoProfile", "-Command",
            "(Get-Item -LiteralPath $env:BUILT_EXE).VersionInfo.ProductVersion",
        ], text=True, env=dict(os.environ, BUILT_EXE=str(exe))).strip()
        if resource != version:
            raise RuntimeError(f"product version mismatch: {resource}")
    else:
        exe = dist / "FCode/FCode"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = {k: v for k, v in os.environ.items()
               if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TMP", "TEMP", "TMPDIR",
                                "LANG", "COMSPEC", "PROGRAMFILES", "PROGRAMFILES(X86)"}}
        env.update(HOME=tmp, USERPROFILE=tmp, LOCALAPPDATA=tmp, APPDATA=tmp,
                   XDG_DATA_HOME=tmp, FCODE_SKIP_LEGACY_CONFIG_MIGRATION="1",
                   FCODE_CONFIG_DIR=str(root / "config"), FCODE_EVOLUTION_DIR=str(root / "evolution"),
                   FCODE_MEMORY_DB=str(root / "memory.sqlite"), FCODE_AUDIT_DIR=str(root / "audit"))
        result = subprocess.run([str(exe), "--smoke-test"], env=env, cwd=tmp, timeout=90)
        logs = list(root.rglob("desktop.log"))
        log = logs[0].read_text(encoding="utf-8") if logs else ""
        marker = f"SMOKE PASS {version} Work Chat Governance"
        if result.returncode or marker not in log:
            raise RuntimeError(f"desktop smoke failed ({result.returncode})\n{log[-2500:]}")
        print(marker)


if __name__ == "__main__":
    main()
