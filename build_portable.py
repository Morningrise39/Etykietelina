"""Build standalone portable Windows executable (dist/Etykietelina.exe) via PyInstaller."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

EXCLUDES = [
    "onnxruntime",
    "numpy",
    "networkx",
    "protobuf",
    "google.protobuf",
    "flatbuffers",
    "yaml",
    "tabulate",
    "psutil",
    "pymupdf_layout",
    "pymupdf4llm",
    "pytest",
    "PIL",
    "matplotlib",
    "scipy",
]


def main() -> int:
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "Etykietelina",
    ]
    for mod in EXCLUDES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(ROOT / "main.py"))

    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=str(ROOT))
    if res.returncode == 0:
        exe = ROOT / "dist" / "Etykietelina.exe"
        if exe.exists():
            mb = exe.stat().st_size / (1024 * 1024)
            print(f"\nGotowe! Plik portable: {exe} ({mb:.1f} MB)")
    return res.returncode


if __name__ == "__main__":
    raise SystemExit(main())
