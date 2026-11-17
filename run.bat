@echo off
rem Sobe o harness no Windows: cria o ambiente Python na primeira vez e abre a interface.
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Preciso do Python 3.9+ ^(https://www.python.org/downloads/ - marque "Add to PATH"^).
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Criando ambiente Python em .venv ^(so na primeira vez^)...
  %PY% -m venv .venv || (echo Falha ao criar o venv & pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install -q --upgrade pip >nul 2>nul
)

rem instala (ou atualiza) as dependencias quando o requirements.txt muda
fc /b requirements.txt .venv\requirements.installed >nul 2>nul
if errorlevel 1 (
  ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt && copy /y requirements.txt .venv\requirements.installed >nul || echo Aviso: dependencias opcionais nao instaladas.
)

if "%HARNESS_BROWSER%"=="1" (
  ".venv\Scripts\python.exe" -c "import playwright" 2>nul || (
    echo Instalando Playwright + Chromium...
    ".venv\Scripts\python.exe" -m pip install -q playwright
    ".venv\Scripts\python.exe" -m playwright install chromium
  )
)

".venv\Scripts\python.exe" -m harness %*
pause
