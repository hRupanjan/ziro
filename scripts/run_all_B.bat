@echo off
REM Launcher: re-index skills, then replay all B* scenarios as sessions bot-test-50..57.
cd /d "%~dp0.."
echo === Re-indexing skills ===
".venv\Scripts\python.exe" -m ziro.skills.loader
echo.
echo === Running all B* scenarios ===
".venv\Scripts\python.exe" -m ziro_cli.cli.run_scenarios --pattern "tmp/B*.json" --prefix bot-test --start 50
echo.
echo ==== FINISHED (exit code %errorlevel%) ====
pause
