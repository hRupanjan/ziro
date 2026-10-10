@echo off
REM Validate the guardrail config + regex/category logic (no model download needed
REM for sections 1-3; sections 4 run only if the ML/PII models are installed).
cd /d "%~dp0.."
".venv\Scripts\python.exe" -m ziro_cli.cli.guard_check
echo.
echo ==== FINISHED (exit code %errorlevel%) ====
pause
