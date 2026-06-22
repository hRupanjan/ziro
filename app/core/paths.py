"""Filesystem locations, anchored to the repo root (not the current directory).

Importing these instead of using relative literals lets the app run correctly
regardless of the working directory it is launched from.
"""
from pathlib import Path

# app/core/paths.py  ->  parents[0]=core  parents[1]=app  parents[2]=repo root
PROJECT_ROOT = Path(__file__).resolve().parents[2]
APP_DIR = PROJECT_ROOT / "app"

# Per-agent config is bundled inside the package (app/agents/<id>/...).
AGENTS_DIR = APP_DIR / "agents"

# Runtime/content directories live at the repo root.
DATA_DIR = PROJECT_ROOT / "data"
SKILLS_DIR = PROJECT_ROOT / "skills"
MODELS_DIR = PROJECT_ROOT / "models"
