@echo off
rem ---------------------------------------------------------------------------
rem  Gerador / Validador de Proxies - atalho para Windows
rem  Uso: dois cliques, ou "iniciar.bat [opcoes do gerador_proxy.py]"
rem  Ex.: iniciar.bat --protocolo http --paises br --quantidade 50
rem ---------------------------------------------------------------------------
setlocal EnableExtensions
chcp 65001 >nul
title Gerador de Proxies

rem pushd (em vez de cd) tambem funciona quando a pasta esta em um caminho UNC.
pushd "%~dp0" || (
    echo Nao foi possivel acessar a pasta do script.
    exit /b 1
)

rem Pausa no final apenas quando o script foi aberto por dois cliques (sem
rem argumentos). Com argumentos ele se comporta como um comando comum.
set "PAUSA="
if "%~1"=="" set "PAUSA=pause"

if not exist "gerador_proxy.py" (
    echo gerador_proxy.py nao foi encontrado nesta pasta:
    echo "%~dp0"
    echo Copie o iniciar.bat para a pasta do projeto.
    popd
    if defined PAUSA pause
    exit /b 1
)

set "PYTHON_CMD="
call :probe py -3
if not defined PYTHON_CMD call :probe python
if not defined PYTHON_CMD call :probe python3

if not defined PYTHON_CMD (
    echo Python 3.10 ou superior nao foi encontrado.
    echo Instale o Python e habilite a opcao para adicionar ao PATH.
    popd
    if defined PAUSA pause
    exit /b 9009
)

rem Saida em UTF-8 no console e nos arquivos, mesmo com redirecionamento.
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

%PYTHON_CMD% "%~dp0gerador_proxy.py" %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo(
    echo O programa encerrou com codigo %RC%.
)

popd
if defined PAUSA pause
exit /b %RC%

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
