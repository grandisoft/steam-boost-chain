"""Compile Windows icon/version resources into .syso for Go builds.

Go's linker automatically embeds *.syso files found in the package directory.
We generate one in cmd/launcher and one in cmd/steamproxy so both exe files
carry the app icon and version info.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RC = ROOT / "tools" / "app.rc"


def find_windres() -> str | None:
    from_env = os.environ.get("WINDRES")
    if from_env and Path(from_env).exists():
        return from_env
    for name in ("windres", "x86_64-w64-mingw32-windres"):
        p = shutil.which(name)
        if p:
            return p
    # winget-installed mingw in this environment
    base = Path(os.path.expanduser("~")) / "AppData/Local/Microsoft/WinGet/Packages"
    for p in base.rglob("windres.exe"):
        return str(p)
    return None


def main() -> None:
    wr = find_windres()
    if not wr:
        print("windres not found; skipping icon resource injection")
        return
    for pkg in ("cmd/launcher", "cmd/steamproxy"):
        out = ROOT / pkg / "app_windows.syso"
        subprocess.check_call(
            [wr, "-i", str(RC), "-o", str(out), "-O", "coff", "-F", "pe-x86-64", "-I", str(ROOT)],
            cwd=str(ROOT),
        )
        print("wrote", out)


if __name__ == "__main__":
    main()
