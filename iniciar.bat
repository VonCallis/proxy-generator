@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
title Gerador de Proxies

set "PYTHON_CMD="
where py >nul 2>&1
if not errorlevel 1 (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if not errorlevel 1 set "PYTHON_CMD=py -3"
)
if not defined PYTHON_CMD (
    where python >nul 2>&1
    if not errorlevel 1 (
        python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if not errorlevel 1 set "PYTHON_CMD=python"
    )
)
if not defined PYTHON_CMD (
    where python3 >nul 2>&1
    if not errorlevel 1 (
        python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if not errorlevel 1 set "PYTHON_CMD=python3"
    )
)
if not defined PYTHON_CMD (
    echo Python 3.10 ou superior nao foi encontrado.
    echo Instale o Python e habilite a opcao para adicionar ao PATH.
    pause
    exit /b 9009
)

%PYTHON_CMD% "%~dp0gerador_proxy.py" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" echo O programa encerrou com codigo %RC%.
echo(
pause
exit /b %RC%
