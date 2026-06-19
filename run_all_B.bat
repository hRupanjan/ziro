@echo off
REM Launcher: re-index skills, then replay all B* scenarios as sessions bot-test-50..57.
cd /d "%~dp0"
echo === Re-indexing skills ===
".venv\Scripts\python.exe" -m skills.loader
echo.
echo === Running all B* scenarios ===
".venv\Scripts\python.exe" run_scenarios.py --pattern "tmp/B*.json" --prefix bot-test --start 50
echo.
echo ==== FINISHED (exit code %errorlevel%) ====
pause
