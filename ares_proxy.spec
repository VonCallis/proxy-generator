# PyInstaller spec — ARES PROXY (interface + motor no mesmo .exe)
# Build:  pyinstaller ares_proxy.spec
import os

from PyInstaller.utils.hooks import collect_all

ctk_datas, ctk_binaries, ctk_hidden = collect_all('customtkinter')

BASE = SPECPATH if 'SPECPATH' in globals() else os.getcwd()
ICON_DATAS = [
    (os.path.join(BASE, name), '.')
    for name in ('ares_proxy.ico', 'ares_proxy.png')
    if os.path.exists(os.path.join(BASE, name))
]

ENGINE_MODULES = [
    'gerador_proxy', 'sites_proxy', 'fontes_proxy',
    'validacao_proxy', 'estado_proxy', 'relatorio_proxy', 'infra_proxy',
]

a = Analysis(
    ['ares_proxy.py'],
    pathex=[],
    binaries=ctk_binaries,
    datas=ctk_datas + ICON_DATAS,
    hiddenimports=ctk_hidden + ENGINE_MODULES,
    hookspath=[],
    runtime_hooks=[],
    excludes=['numpy', 'pandas', 'PIL', 'cv2', 'matplotlib', 'pytest'],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='ARES Proxy',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    runtime_tmpdir=None,
    console=False,
    icon='ares_proxy.ico',
)
