#!/usr/bin/env bash
#
# Restructure the repo into the target architecture:
#
#   app/                      all Python source + bundled per-agent config
#     main.py                 interactive entry point  (python -m app.main)
#     core/                   config.py, agent_profiles.py, paths.py
#     cli/                    chat_once.py, manage_agents.py, run_scenarios.py,
#                             show_graph.py, startup.py, guard_check.py (was test_guardrails.py)
#     graph/ guardrails/ memory/ rag/ tools/   (domain packages, unchanged)
#     agents/                 per-agent config (registry.yaml + <id>/ folders)
#   skills/  data/  models/  tests/  docs/      (unchanged at root)
#
# Imports are rewritten:  config -> app.core.config, agent_profiles -> app.core.agent_profiles,
#                         graph/guardrails/memory/rag/tools -> app.<pkg>
#
# Run from the repo root:   bash migrate_to_app.sh
# Roll back:                git reset --hard HEAD && git clean -fd
# Verify:                   pytest   then   python -m app.main --user test --agent default
#
set -euo pipefail
cd "$(dirname "$0")"

git rev-parse --is-inside-work-tree >/dev/null 2>&1 || { echo "Not a git repo."; exit 1; }
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "You have uncommitted changes. Commit or stash them first (so you can roll back).";
fi

# 1. package skeleton
mkdir -p app/core app/cli
: > app/__init__.py
: > app/core/__init__.py
: > app/cli/__init__.py

cat > app/core/paths.py <<'PY'
"""Filesystem locations, anchored to the repo root (not the current directory)."""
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
PY

git add app/__init__.py app/core/__init__.py app/cli/__init__.py app/core/paths.py

# 2. domain packages -> app/
for pkg in graph guardrails memory rag tools; do
  [ -e "$pkg" ] && git mv "$pkg" "app/$pkg" || echo "skip (missing): $pkg"
done

# 3. core modules -> app/core/
for m in config.py agent_profiles.py; do
  [ -e "$m" ] && git mv "$m" "app/core/$m" || echo "skip (missing): $m"
done

# 4. primary entry point -> app/main.py (top of the package)
[ -e main.py ] && git mv main.py app/main.py || echo "skip (missing): main.py"

# 5. secondary entry points -> app/cli/ (guard_check.py was test_guardrails.py)
declare -A CLI=(
  [chat_once.py]=chat_once.py
  [manage_agents.py]=manage_agents.py
  [run_scenarios.py]=run_scenarios.py
  [show_graph.py]=show_graph.py
  [startup.py]=startup.py
  [test_guardrails.py]=guard_check.py
)
for src in "${!CLI[@]}"; do
  [ -e "$src" ] && git mv "$src" "app/cli/${CLI[$src]}" || echo "skip (missing): $src"
done

# 6. per-agent config -> app/agents/
[ -e agents ] && git mv agents app/agents || true

# 7. rewrite imports across ALL tracked .py files
CORE='config|agent_profiles'
PKGS='graph|guardrails|memory|rag|tools'
while IFS= read -r f; do
  sed -i -E "s/^([[:space:]]*)from (${CORE})\b/\1from app.core.\2/" "$f"
  sed -i -E "s/^([[:space:]]*)from (${PKGS})\b/\1from app.\2/" "$f"
  sed -i -E "s/^([[:space:]]*)import (${CORE})$/\1import app.core.\2 as \2/" "$f"
  sed -i -E "s/^([[:space:]]*)import (${PKGS})$/\1import app.\2 as \2/" "$f"
done < <(git ls-files '*.py')

# 8. anchor the agents dir to paths.py (cwd-independent)
sed -i -E 's#^AGENTS_DIR = Path\("agents"\)#from app.core.paths import AGENTS_DIR#' \
  app/core/agent_profiles.py

# 9. VS Code launch configs
mkdir -p .vscode
cat > .vscode/launch.json <<'JSON'
{
    "version": "0.2.0",
    "configurations": [
        {"name": "DeepAgent: Run (pick agent)", "type": "debugpy", "request": "launch",
         "module": "app.main", "cwd": "${workspaceFolder}", "console": "integratedTerminal",
         "args": ["--user", "${input:userId}", "--agent", "${input:agentId}", "--thread", "${input:threadId}"]},
        {"name": "DeepAgent: Run (interactive picker)", "type": "debugpy", "request": "launch",
         "module": "app.main", "cwd": "${workspaceFolder}", "console": "integratedTerminal",
         "args": ["--user", "${input:userId}", "--thread", "${input:threadId}"]},
        {"name": "DeepAgent: Run Life Coach (default)", "type": "debugpy", "request": "launch",
         "module": "app.main", "cwd": "${workspaceFolder}", "console": "integratedTerminal",
         "args": ["--user", "${input:userId}", "--agent", "default", "--thread", "${input:threadId}"]},
        {"name": "DeepAgent: Run Researcher", "type": "debugpy", "request": "launch",
         "module": "app.main", "cwd": "${workspaceFolder}", "console": "integratedTerminal",
         "args": ["--user", "${input:userId}", "--agent", "researcher", "--thread", "${input:threadId}"]},
        {"name": "DeepAgent: chat_once (single-shot)", "type": "debugpy", "request": "launch",
         "module": "app.cli.chat_once", "cwd": "${workspaceFolder}", "console": "integratedTerminal",
         "args": ["--user", "${input:userId}", "--agent", "${input:agentId}", "--message", "${input:message}"]},
        {"name": "DeepAgent: manage agents (list)", "type": "debugpy", "request": "launch",
         "module": "app.cli.manage_agents", "cwd": "${workspaceFolder}", "console": "integratedTerminal",
         "args": ["list"]},
        {"name": "Python Debugger: Current File with Arguments", "type": "debugpy", "request": "launch",
         "program": "${file}", "console": "integratedTerminal", "args": "${command:pickArgs}"}
    ],
    "inputs": [
        {"id": "userId", "type": "promptString", "description": "User ID (scopes long-term memory)", "default": "test-user"},
        {"id": "agentId", "type": "pickString", "description": "Agent to run", "options": ["default", "researcher"], "default": "default"},
        {"id": "threadId", "type": "promptString", "description": "Thread ID to resume (blank for new session)", "default": ""},
        {"id": "message", "type": "promptString", "description": "Message (chat_once single-shot)", "default": "Hello"}
    ]
}
JSON

echo
echo "Migration staged. Review: git status / git diff --staged"
echo "Verify:  pytest   then   python -m app.main --user test --agent default"
echo "Roll back: git reset --hard HEAD && git clean -fd"
