@echo off
chcp 65001 >nul
title Cockpit Global DSH-Core (Bureau Virtuel IA n°2)
echo =====================================================================
echo   BASCULE VERS LE BUREAU VIRTUEL WINDOWS N°2 (COCKPIT INFRA DSH-CORE)
echo =====================================================================

powershell -Command "$wshell = New-Object -ComObject wscript.shell; $wshell.SendKeys('^#{RIGHT}')"
timeout /t 2 >nul

cd /d A:\dsh-core

echo.
echo [1/6] Demarrage d'Ollama (Local Models)...
tasklist /FI "IMAGENAME eq ollama.exe" 2>NUL | find /I /N "ollama.exe">NUL
if "%ERRORLEVEL%"=="0" (
    echo   -> Ollama est deja actif.
) else (
    start "Ollama Server" /min cmd /c "ollama serve"
    timeout /t 3 >nul
)

echo.
echo [2/6] Demarrage des conteneurs Docker (Qdrant 6333, Neo4j 7474, Langfuse 3000)...
docker compose up -d

echo.
echo [3/6] Demarrage du moteur LangGraph & API DSH-Core (Port 8000 via .venv-v3)...
start "DSH-Core LangGraph API (8000)" /min cmd /k "call A:\dsh-core\.venv-v3\Scripts\activate.bat && uvicorn api:app --host 127.0.0.1 --port 8000 --reload"

echo.
echo [4/6] Lancement de Hermes Dashboard (Port 9119)...
start "Hermes Dashboard (9119)" /min cmd /k "hermes dashboard"

echo.
echo [5/6] Ouverture de VS Code sur A:\dsh-core et A:\apd-compta...
call code "A:\dsh-core" "A:\apd-compta" "A:\obsidian"

echo.
echo [6/6] Ouverture des Tableaux de Bord Web...
timeout /t 4 >nul
start http://127.0.0.1:9119
start http://127.0.0.1:8000/docs
start http://localhost:6333/dashboard
start http://localhost:7474
