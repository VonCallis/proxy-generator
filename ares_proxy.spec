# PyInstaller spec — ARES PROXY (interface + motor no mesmo .exe)
# Build:  pyinstaller ares_proxy.spec
from PyInstaller.utils.hooks import collect_all

ctk_datas, ctk_binaries, ctk_hidden = collect_all('customtkinter')

ENGINE_MODULES = [
    'gerador_proxy', 'sites_proxy', 'fontes_proxy',
    'validacao_proxy', 'estado_proxy', 'relatorio_proxy', 'infra_proxy',
]

a = Analysis(
    ['ares_proxy.py'],
    pathex=[],
    binaries=ctk_binaries,
    datas=ctk_datas,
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
