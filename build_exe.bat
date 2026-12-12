@echo off
setlocal
title Compilar ARES Proxy
cd /d "%~dp0"

echo ============================================
echo   ARES PROXY - gerando o executavel (.exe)
echo ============================================
echo.

where python >nul 2>&1
if errorlevel 1 (
  echo Python nao encontrado no PATH. Instale o Python 3.10+ e marque "Add to PATH".
  pause
  exit /b 1
)

echo [1/3] Instalando dependencias...
python -m pip install --upgrade pip >nul
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
  echo Falha ao instalar dependencias.
  pause
  exit /b 1
)

echo.
echo [2/3] Compilando com PyInstaller...
python -m PyInstaller --noconfirm ares_proxy.spec
if errorlevel 1 (
  echo Falha na compilacao.
  pause
  exit /b 1
)

echo.
echo [3/3] Pronto.
echo O executavel esta em:  "%~dp0dist\ARES Proxy.exe"
echo.
pause
