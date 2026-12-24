"""Build a standalone Windows x64 GUI archive from a verified FFmpeg input."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
FFMPEG_RELEASE = "autobuild-2026-12-23-12-40"
FFMPEG_ARCHIVE = "ffmpeg-n8.1.4-43-gfc652537fd-win64-lgpl-8.1.zip"
FFMPEG_SHA256 = "9669430b586a37f44e5f112645f287a01ce668e64b8c20daeb0b64fcbcad1bcb"
ARCHIVE_NAME = "TempDataAcq-windows-x64.zip"


def copy_license_tree(name: str, destination: Path) -> None:
    distribution = importlib.metadata.distribution(name)
    for entry in distribution.files or ():
        if len(entry.parts) < 3 or not entry.parts[0].endswith(".dist-info") or entry.parts[1] != "licenses":
            continue
        path = destination.joinpath(name, *entry.parts[2:])
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(distribution.locate_file(entry), path)


def build(archive: Path, output: Path) -> Path:
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != FFMPEG_SHA256:
            raise ValueError(f"FFmpeg SHA-256 mismatch. Expected {FFMPEG_ARCHIVE} from {FFMPEG_RELEASE}.")
    output.mkdir(parents=True, exist_ok=True)
    result = output / ARCHIVE_NAME
    if result.exists():
        raise FileExistsError(result)

    with tempfile.TemporaryDirectory(prefix="build-windows-", dir=output) as work:
        build_root = Path(work)
        subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--onedir", "--windowed", "--noupx",
             "--name", "TempDataAcq", "--paths", str(ROOT), "--workpath", str(build_root / "work"),
             "--distpath", str(build_root / "dist"), "--specpath", str(build_root),
             str(ROOT / "tools" / "windows_entry.py")],
            cwd=ROOT, check=True,
        )
        package = build_root / "dist" / "TempDataAcq"
        # Qt uses Windows' ICU ABI. PyInstaller can pick up CPython's ICU 73 DLLs
        # with the same filename and cause QtWidgets to fail during import.
        for dll in ("icuuc.dll", "icudt73.dll"):
            (package / "_internal" / dll).unlink(missing_ok=True)
        ffmpeg = package / "ffmpeg"
        ffmpeg.mkdir()
        with zipfile.ZipFile(archive) as source:
            for source_name, target_name in (("bin/ffmpeg.exe", "ffmpeg.exe"), ("LICENSE.txt", "LICENSE.txt")):
                with source.open(f"{Path(FFMPEG_ARCHIVE).stem}/{source_name}") as compressed:
                    with (ffmpeg / target_name).open("wb") as stream:
                        shutil.copyfileobj(compressed, stream)
        license_root = package / "third_party_licenses"
        license_root.mkdir()
        for distribution in ("numpy", "PySide6-Essentials", "shiboken6", "PyInstaller"):
            copy_license_tree(distribution, license_root)
        shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", license_root / "Python-LICENSE.txt")
        shutil.copytree(ROOT / "docs" / "third_party_licenses", license_root, dirs_exist_ok=True)
        shutil.copyfile(ROOT / "docs" / "windows_portable.md", package / "Windows-便携版说明.md")
        shutil.copyfile(ROOT / "docs" / "p1_quick_guide.md", package / "现场操作指南.md")

        pending = build_root / ARCHIVE_NAME
        with zipfile.ZipFile(pending, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=4) as zipped:
            for path in sorted(package.rglob("*")):
                if path.is_file():
                    zipped.write(path, path.relative_to(package.parent).as_posix())
        os.replace(pending, result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg-archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if sysconfig.get_platform() != "win-amd64":
        parser.error("Build with x64 CPython on Windows.")
    if sys.version_info[:2] != (3, 13):
        parser.error("The Windows portable build uses Python 3.13 x64.")
    print(build(args.ffmpeg_archive.resolve(), args.output.resolve()))
