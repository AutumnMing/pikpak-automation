# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（--noconsole --onedir）."""

from pathlib import Path

spec_dir = Path(SPECPATH)
repo_root = spec_dir.parent
web_dir = repo_root / "src" / "pikpak_automation" / "web"

a = Analysis(
    [str(spec_dir / "gui_entry.py")],
    pathex=[str(repo_root / "src")],
    binaries=[],
    datas=[
        (str(web_dir / "templates"), "pikpak_automation/web/templates"),
        (str(web_dir / "static"), "pikpak_automation/web/static"),
    ],
    hiddenimports=[
        "pikpak_automation.gui",
        "pikpak_automation.gui.app",
        "pikpak_automation.gui.bridge",
        "pikpak_automation.gui.tray",
        "aiosqlite",
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.lifespan.on",
    ],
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
    name="pikpak-gui",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="pikpak-gui",
)
