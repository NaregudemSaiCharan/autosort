# -*- mode: python ; coding: utf-8 -*-
"""Cross-platform PyInstaller specification for AutoSort."""

from __future__ import annotations

import sys
from pathlib import Path

SPEC_DIR = Path(SPECPATH).resolve()
ROOT_DIR = SPEC_DIR.parent
SRC_DIR = ROOT_DIR / "src"
ENTRY_SCRIPT = SPEC_DIR / "entry.py"

datas = [
    (str(ROOT_DIR / "config" / "rules.json"), "config"),
]
png_icon = ROOT_DIR / "assets" / "autosort.png"
if png_icon.is_file():
    datas.append((str(png_icon), "assets"))

ico_icon = ROOT_DIR / "assets" / "autosort.ico"
icns_icon = ROOT_DIR / "assets" / "autosort.icns"

if sys.platform == "win32":
    exe_icon = str(ico_icon) if ico_icon.is_file() else None
    use_console = False
elif sys.platform == "darwin":
    exe_icon = str(icns_icon) if icns_icon.is_file() else None
    use_console = False
else:
    exe_icon = None
    use_console = True

block_cipher = None

a = Analysis(
    [str(ENTRY_SCRIPT)],
    pathex=[str(SRC_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "tkinter",
        "tkinter.ttk",
        "tkinter.filedialog",
        "tkinter.messagebox",
        "tkinter.scrolledtext",
        "download_sorter",
        "download_sorter.autostart",
        "download_sorter.cli",
        "download_sorter.config",
        "download_sorter.daemon",
        "download_sorter.gui",
        "download_sorter.history",
        "download_sorter.organizer",
        "download_sorter.runtime",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["unittest", "pytest", "numpy", "matplotlib", "PIL", "scipy"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

if sys.platform == "darwin":
    # On macOS, onedir + BUNDLE produces a fast-launching native AutoSort.app
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="AutoSort",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=use_console,
        disable_windowed_traceback=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=exe_icon,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.zipfiles,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="AutoSort",
    )
    app = BUNDLE(
        coll,
        name="AutoSort.app",
        icon=exe_icon,
        bundle_identifier="com.autosort.app",
        info_plist={
            "CFBundleDisplayName": "AutoSort",
            "CFBundleShortVersionString": "2.0.0",
            "CFBundleVersion": "2.0.0",
            "NSHighResolutionCapable": True,
            "LSUIElement": False,
        },
    )
else:
    # On Linux and Windows, onefile produces a single downloadable executable
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.zipfiles,
        a.datas,
        [],
        name="AutoSort",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=use_console,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=exe_icon,
    )
