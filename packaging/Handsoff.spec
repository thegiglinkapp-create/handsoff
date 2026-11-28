# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Handsoff.
# Build from this folder:  pyinstaller Handsoff.spec   ->  dist\Handsoff\Handsoff.exe
# Run fetch_model.py first so the speech model is bundled and the app works offline.
import os

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.abspath(os.path.join(SPECPATH, '..'))

datas = [(os.path.join(ROOT, 'talk_to_claude.ico'), '.'),
         (os.path.join(ROOT, 'talk_to_claude.png'), '.')]
if os.path.isdir(os.path.join(ROOT, 'models')):
    datas.append((os.path.join(ROOT, 'models'), 'models'))
binaries = []
hiddenimports = ['claude_ui']
for pkg in ('customtkinter', 'faster_whisper', 'ctranslate2', 'uiautomation',
            '_sounddevice_data', 'onnxruntime', 'av'):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    [os.path.join(ROOT, 'talk_to_claude.py')],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Handsoff',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[os.path.join(ROOT, 'talk_to_claude.ico')],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Handsoff',
)
