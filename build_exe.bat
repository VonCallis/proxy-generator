@echo off
rem ---------------------------------------------------------------------------
rem  ARES PROXY - compila a interface em um executavel unico com PyInstaller.
rem  Saida esperada: dist\ARES Proxy.exe
rem ---------------------------------------------------------------------------
setlocal EnableExtensions
chcp 65001 >nul
title Compilar ARES Proxy

pushd "%~dp0" || (
    echo Nao foi possivel acessar a pasta do script.
    exit /b 1
)

set "PAUSA="
if "%~1"=="" set "PAUSA=pause"

echo ============================================
echo   ARES PROXY - gerando o executavel (.exe)
echo ============================================
echo.

if not exist "ares_proxy.py" (
    echo ares_proxy.py nao foi encontrado nesta pasta:
    echo "%~dp0"
    echo Copie o build_exe.bat para a pasta do projeto.
    popd
    if defined PAUSA pause
    exit /b 1
)
if not exist "ares_proxy.spec" (
    echo ares_proxy.spec nao foi encontrado. A compilacao precisa desse arquivo.
    popd
    if defined PAUSA pause
    exit /b 1
)
if not exist "requirements.txt" (
    echo requirements.txt nao foi encontrado. Instale o customtkinter manualmente.
    popd
    if defined PAUSA pause
    exit /b 1
)

set "PYTHON_CMD="
call :probe py -3
if not defined PYTHON_CMD call :probe python
if not defined PYTHON_CMD call :probe python3

if not defined PYTHON_CMD (
    echo Python 3.10 ou superior nao foi encontrado no PATH.
    echo Instale o Python e marque "Add python.exe to PATH".
    popd
    if defined PAUSA pause
    exit /b 1
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

echo [1/3] Instalando dependencias...
rem Falha ao atualizar o pip nao deve interromper a compilacao.
%PYTHON_CMD% -m pip install --upgrade pip >nul 2>&1
%PYTHON_CMD% -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
    echo.
    echo Falha ao instalar as dependencias do projeto.
    echo Verifique a conexao com a internet e tente novamente.
    popd
    if defined PAUSA pause
    exit /b 1
)

echo.
echo [2/3] Compilando com PyInstaller...
rem --noconfirm substitui o build/dist anteriores sem perguntar.
%PYTHON_CMD% -m PyInstaller --noconfirm ares_proxy.spec
if errorlevel 1 (
    echo.
    echo Falha na compilacao. Veja as mensagens do PyInstaller acima.
    popd
    if defined PAUSA pause
    exit /b 1
)

if not exist "dist\ARES Proxy.exe" (
    echo.
    echo O PyInstaller terminou sem gerar "dist\ARES Proxy.exe".
    echo Confira a pasta dist e o arquivo ares_proxy.spec.
    popd
    if defined PAUSA pause
    exit /b 1
)

echo.
echo [3/3] Pronto.
echo O executavel esta em:  "%~dp0dist\ARES Proxy.exe"
echo.
popd
if defined PAUSA pause
exit /b 0

rem --- sub-rotina: testa um interpretador e guarda o primeiro com Python 3.10+ ---
:probe
rem %1 = executavel (py, python, python3)   %2 = argumento opcional (-3)
set "CANDIDATO=%~1"
if not "%~2"=="" set "CANDIDATO=%~1 %~2"
where %~1 >nul 2>&1
if errorlevel 1 exit /b 1
%CANDIDATO% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 exit /b 1
set "PYTHON_CMD=%CANDIDATO%"
exit /b 0
