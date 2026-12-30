#!/usr/bin/env python3
"""Build downloadable standalone AutoSort executables for the current OS."""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = ROOT / "packaging" / "autosort.spec"
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"
OUT_DIR = ROOT / "release-dist"


def _arch_label() -> str:
    machine = platform.machine().lower()
    mapping = {
        "amd64": "x86_64",
        "x64": "x86_64",
        "x86_64": "x86_64",
        "aarch64": "arm64",
        "arm64": "arm64",
    }
    return mapping.get(machine, machine)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _smoke_test(binary: Path) -> None:
    print(f"Smoke-testing {binary} ...")
    res = subprocess.run([str(binary), "--version"], capture_output=True, text=True, check=False)
    if sys.platform != "win32" and res.returncode != 0:
        raise RuntimeError(f"Smoke test --version failed ({res.returncode}): {res.stderr}")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        target = tmp_path / "Sample"
        state = tmp_path / "state"
        target.mkdir()
        sample_file = target / "hello.txt"
        sample_file.write_text("autosort smoke test", encoding="utf-8")
        old_ts = 1_700_000_000
        os.utime(sample_file, (old_ts, old_ts))

        run_res = subprocess.run(
            [str(binary), "run-once", "--dir", str(target), "--state-dir", str(state)],
            capture_output=True,
            text=True,
            check=False,
        )
        if run_res.returncode != 0:
            raise RuntimeError(f"Smoke test run-once failed ({run_res.returncode}): {run_res.stderr}")
        moved = target / "Documents" / "hello.txt"
        if not moved.is_file():
            raise RuntimeError(f"Smoke test failed: expected {moved} to exist")

        undo_res = subprocess.run(
            [str(binary), "undo", "--state-dir", str(state)],
            capture_output=True,
            text=True,
            check=False,
        )
        if undo_res.returncode != 0 or not sample_file.is_file():
            raise RuntimeError(f"Smoke test undo failed ({undo_res.returncode}): {undo_res.stderr}")
    print("Smoke test PASSED.")


def _package_linux(binary: Path, arch: str) -> list[Path]:
    outputs: list[Path] = []
    standalone = OUT_DIR / f"AutoSort-linux-{arch}"
    shutil.copy2(binary, standalone)
    standalone.chmod(standalone.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    outputs.append(standalone)

    bundle_name = f"AutoSort-linux-{arch}"
    staging = OUT_DIR / f"_staging_{bundle_name}"
    if staging.exists():
        shutil.rmtree(staging)
    pkg_dir = staging / bundle_name
    pkg_dir.mkdir(parents=True)

    shutil.copy2(standalone, pkg_dir / "AutoSort")
    icon_src = ROOT / "assets" / "autosort.png"
    if icon_src.is_file():
        shutil.copy2(icon_src, pkg_dir / "autosort.png")

    (pkg_dir / "install-desktop.sh").write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "APP_DIR=\"$(cd \"$(dirname \"$0\")\" && pwd)\"\n"
        "mkdir -p \"$HOME/.local/bin\" \"$HOME/.local/share/applications\" \"$HOME/.local/share/icons/hicolor/256x256/apps\"\n"
        "install -m 755 \"$APP_DIR/AutoSort\" \"$HOME/.local/bin/autosort\"\n"
        "if [ -f \"$APP_DIR/autosort.png\" ]; then\n"
        "  install -m 644 \"$APP_DIR/autosort.png\" \"$HOME/.local/share/icons/hicolor/256x256/apps/autosort.png\"\n"
        "fi\n"
        "cat > \"$HOME/.local/share/applications/autosort.desktop\" <<EOF\n"
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=AutoSort\n"
        "Comment=Automatically organize selected folders\n"
        "Exec=$HOME/.local/bin/autosort\n"
        "Icon=autosort\n"
        "Terminal=false\n"
        "Categories=Utility;FileManager;\n"
        "EOF\n"
        "echo \"Installed AutoSort to ~/.local/bin/autosort and added it to your app launcher.\"\n",
        encoding="utf-8",
    )
    (pkg_dir / "install-desktop.sh").chmod(0o755)

    (pkg_dir / "README-FIRST.txt").write_text(
        "AutoSort for Linux (No Python required)\n"
        "========================================\n\n"
        "1. Double-click or run ./AutoSort to open the desktop app.\n"
        "2. Optional: run ./install-desktop.sh to add AutoSort to your application menu.\n",
        encoding="utf-8",
    )

    tar_path = OUT_DIR / f"{bundle_name}.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tar:
        tar.add(pkg_dir, arcname=bundle_name)
    shutil.rmtree(staging)
    outputs.append(tar_path)
    return outputs


def _package_windows(binary: Path, arch: str) -> list[Path]:
    standalone = OUT_DIR / f"AutoSort-windows-{arch}.exe"
    shutil.copy2(binary, standalone)
    return [standalone]


def _package_macos(app_bundle: Path, arch: str) -> list[Path]:
    outputs: list[Path] = []
    zip_path = OUT_DIR / f"AutoSort-macos-{arch}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in app_bundle.rglob("*"):
            rel = file_path.relative_to(app_bundle.parent)
            if file_path.is_file() or file_path.is_symlink():
                zf.write(file_path, arcname=str(rel))
    outputs.append(zip_path)

    if shutil.which("hdiutil"):
        dmg_path = OUT_DIR / f"AutoSort-macos-{arch}.dmg"
        staging = OUT_DIR / "_dmg_staging"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        shutil.copytree(app_bundle, staging / "AutoSort.app", symlinks=True)
        (staging / "Applications").symlink_to("/Applications")
        subprocess.run(
            [
                "hdiutil",
                "create",
                "-volname",
                "AutoSort",
                "-srcfolder",
                str(staging),
                "-ov",
                "-format",
                "UDZO",
                str(dmg_path),
            ],
            check=True,
        )
        shutil.rmtree(staging)
        outputs.append(dmg_path)
    return outputs


def main() -> int:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print(
            "PyInstaller is not installed in this Python environment.\n"
            "Install build dependency once with:\n"
            "  python3 -m pip install pyinstaller pillow",
            file=sys.stderr,
        )
        return 1

    if not (ROOT / "assets" / "autosort.png").is_file():
        print("Warning: assets/autosort.png not found; run scripts/generate_icons.py to generate icons.")

    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    OUT_DIR.mkdir(parents=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR),
        str(SPEC_PATH),
    ]
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, cwd=str(ROOT), check=True)

    arch = _arch_label()
    if sys.platform == "darwin":
        app_bundle = DIST_DIR / "AutoSort.app"
        inner_bin = app_bundle / "Contents" / "MacOS" / "AutoSort"
        _smoke_test(inner_bin)
        artifacts = _package_macos(app_bundle, arch)
    elif sys.platform == "win32":
        binary = DIST_DIR / "AutoSort.exe"
        _smoke_test(binary)
        artifacts = _package_windows(binary, arch)
    else:
        binary = DIST_DIR / "AutoSort"
        _smoke_test(binary)
        artifacts = _package_linux(binary, arch)

    checksum_lines = [f"{_sha256(p)}  {p.name}" for p in artifacts]
    checksum_file = OUT_DIR / f"SHA256SUMS-{sys.platform}-{arch}.txt"
    checksum_file.write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")

    print("\nBuilt downloadable artifacts:")
    for item in [*artifacts, checksum_file]:
        size_mb = item.stat().st_size / (1024 * 1024)
        print(f"  {item} ({size_mb:.2f} MiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
