@echo off
title DSH Tuile Switcher — Lanceur
cd /d "%~dp0"

echo [DSH] Demarrage de DSH Tuile Switcher sur http://localhost:8095 ...
start "DSH Tuile Switcher (:8095)" "%~dp0.venv-v3\Scripts\python.exe" "%~dp0scripts\tuile_switcher_app.py"

timeout /t 2 /nobreak >nul
start "" "http://localhost:8095"
exit /b 0
