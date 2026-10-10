@echo off
REM Launcher: re-index skills, then replay B001 only (returning-user validation).
cd /d "%~dp0.."
echo === Re-indexing skills ===
".venv\Scripts\python.exe" -m ziro.skills.loader
echo.
echo === Running B001 ===
".venv\Scripts\python.exe" -m ziro_cli.cli.run_scenarios --pattern "tmp/B*.json" --only B001 --prefix bot-test --start 42
echo.
echo ==== FINISHED (exit code %errorlevel%) ====
pause
