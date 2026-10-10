@echo off
REM Launcher: re-index skills, then replay all S* scenarios as sessions bot-test-1..N.
cd /d "%~dp0.."
echo === Re-indexing skills ===
".venv\Scripts\python.exe" -m ziro.skills.loader
echo.
echo === Running all S* scenarios ===
".venv\Scripts\python.exe" -m ziro_cli.cli.run_scenarios --pattern "tmp/S*.json" --prefix bot-test --start 30
echo.
echo ==== FINISHED (exit code %errorlevel%) ====
pause
