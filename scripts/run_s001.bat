@echo off
REM Launcher: re-index skills (picks up SKILL.md edits), then replay S001 only.
cd /d "%~dp0.."
echo === Re-indexing skills ===
".venv\Scripts\python.exe" -m ziro.skills.loader
echo.
echo === Running S001 ===
".venv\Scripts\python.exe" -m ziro_cli.cli.run_scenarios --only S001 --prefix bot-test --start 21
echo.
echo ==== FINISHED (exit code %errorlevel%) ====
pause
