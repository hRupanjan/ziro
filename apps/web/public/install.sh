#!/usr/bin/env bash
# Ziro installer for macOS and Linux.
#
# Installs ziro into a versioned environment and puts a `ziro` shim on PATH.
# Needs nothing but Python 3.11.9 to 3.14; no pipx, no uv, no admin rights.
#
#   curl -fsSL https://ziro-agent.com/install.sh | bash
#
# Each release lives in its own environment under ~/.ziro/versions/<version>,
# and a one-line `current` file selects the live one. The shim reads that file
# on every launch, so `ziro upgrade` never writes to anything that is running:
# it builds the new version beside the old one and replaces the pointer. See
# ziro/core/install_layout.py.
#
# Served as a static asset by the web app (apps/web), which is why it lives in
# its public/ directory. It is the ONLY copy in the repo: edit it here and it
# ships on the next deploy.
#
# To run it straight from a checkout:  bash apps/web/public/install.sh
#
# Environment overrides:
#   ZIRO_HOME         install root            (default ~/.ziro)
#   ZIRO_BIN_DIR      where the shim goes     (default ~/.local/bin)
#   ZIRO_VERSION      pin a version           (default: latest)
#   ZIRO_INDEX_URL    serves ziro + ziro-core (default https://pypi.org/simple/)
#   ZIRO_EXTRA_INDEX  serves every dependency (default https://pypi.org/simple/)
#                     A private mirror must be set as both.
#   ZIRO_PYTHON       force a specific python interpreter
#
# Flags: --uninstall, --version <v>, --testpypi, --help

set -euo pipefail

ZIRO_HOME="${ZIRO_HOME:-$HOME/.ziro}"
ZIRO_BIN_DIR="${ZIRO_BIN_DIR:-$HOME/.local/bin}"
ZIRO_INDEX_URL="${ZIRO_INDEX_URL:-https://pypi.org/simple/}"
ZIRO_EXTRA_INDEX="${ZIRO_EXTRA_INDEX:-https://pypi.org/simple/}"
ZIRO_VERSION="${ZIRO_VERSION:-}"

VERSIONS_DIR="$ZIRO_HOME/versions"
STAGING_DIR="$VERSIONS_DIR/.staging"
TOOLS_DIR="$ZIRO_HOME/tools"
CURRENT_FILE="$ZIRO_HOME/current"
PREV_FILE="$ZIRO_HOME/previous"
# The pre-versioning layout: one environment, shims hardcoded to it.
LEGACY_VENV="$ZIRO_HOME/venv"
MIN_PY="3.11.9"
MAX_PY="3.14"
# Entry points from pyproject [project.scripts]. `ziro` is the one users type.
SHIMS="ziro ziro-once manage-agents"

# ANSI only when stdout is a terminal, so piping the log to a file stays clean.
if [ -t 1 ]; then
  BOLD=$'\033[1m'; DIM=$'\033[2m'; RED=$'\033[31m'; GREEN=$'\033[32m'
  YELLOW=$'\033[33m'; LIME=$'\033[38;5;154m'; RESET=$'\033[0m'
else
  BOLD=''; DIM=''; RED=''; GREEN=''; YELLOW=''; LIME=''; RESET=''
fi

say()  { printf '%s\n' "$*"; }
step() { printf '%s==>%s %s\n' "$LIME" "$RESET" "$*"; }
warn() { printf '%swarning:%s %s\n' "$YELLOW" "$RESET" "$*" >&2; }
die()  { printf '%serror:%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }

usage() {
  cat <<'USAGE'
Ziro installer

  install.sh                 install or upgrade ziro
  install.sh --version 0.2.5 install a specific version
  install.sh --testpypi      try a test build from TestPyPI, before its release
  install.sh --uninstall     remove the install and its shims
  install.sh --help          this message

Environment: ZIRO_HOME, ZIRO_BIN_DIR, ZIRO_VERSION, ZIRO_INDEX_URL,
ZIRO_EXTRA_INDEX, ZIRO_PYTHON
USAGE
}

# The venv layout differs by platform: POSIX gets bin/, but a Windows Python
# (Git Bash, MSYS) gets Scripts/ with .exe suffixes. Resolve it rather than
# assume, so the same script works under WSL, Git Bash, macOS, and Linux.
venv_bin_dir() {
  local env="$1"
  if [ -d "$env/bin" ]; then
    printf '%s' "$env/bin"
  elif [ -d "$env/Scripts" ]; then
    printf '%s' "$env/Scripts"
  else
    return 1
  fi
}

# First existing path among "<dir>/<name>" and "<dir>/<name>.exe".
venv_exe() {
  local dir="$1" name="$2"
  if [ -f "$dir/$name" ]; then printf '%s' "$dir/$name"
  elif [ -f "$dir/$name.exe" ]; then printf '%s' "$dir/$name.exe"
  else return 1
  fi
}

# The shim resolves the live version at run time, so an upgrade only rewrites
# `current` and never this file. That matters: sh reads a script by byte offset
# while it runs, and replacing one in place resumes it inside the new text.
shim_body() {
  local name="$1"
  cat <<SHIM
#!/bin/sh
ZIRO_ROOT="$ZIRO_HOME"
ZIRO_VER="\$(cat "\$ZIRO_ROOT/current" 2>/dev/null)"
ZIRO_EXE="\$ZIRO_ROOT/versions/\$ZIRO_VER/bin/$name"
if [ -z "\$ZIRO_VER" ] || [ ! -x "\$ZIRO_EXE" ]; then
  echo "ziro is not installed correctly: no usable version under \$ZIRO_ROOT/versions" >&2
  echo "Reinstall with: curl -fsSL https://ziro-agent.com/install.sh | bash" >&2
  exit 1
fi
exec "\$ZIRO_EXE" "\$@"
SHIM
}

uninstall() {
  step "Removing shims from $ZIRO_BIN_DIR"
  for name in $SHIMS; do
    target="$ZIRO_BIN_DIR/$name"
    # Only remove a shim that points into our install. Never touch an unrelated
    # binary that happens to share the name.
    if [ -f "$target" ] && grep -qF "$ZIRO_HOME" "$target" 2>/dev/null; then
      rm -f "$target"
      say "  removed $target"
    elif [ -e "$target" ]; then
      warn "left $target alone: it does not point at $ZIRO_HOME"
    fi
  done

  for dir in "$VERSIONS_DIR" "$TOOLS_DIR" "$LEGACY_VENV"; do
    if [ -d "$dir" ]; then
      step "Removing $dir"
      rm -rf "$dir"
    fi
  done
  rm -f "$CURRENT_FILE" "$PREV_FILE"

  say ""
  say "${GREEN}Uninstalled.${RESET}"
  # Config, memories, and threads are deliberately kept. Losing a user's
  # conversation history to an uninstall would be unrecoverable.
  if [ -d "$ZIRO_HOME" ]; then
    say "${DIM}Your settings and data are still in $ZIRO_HOME.${RESET}"
    say "${DIM}Delete it yourself if you want them gone: rm -rf $ZIRO_HOME${RESET}"
  fi
}

# Print the first interpreter from MIN_PY to MAX_PY, or nothing. On anything
# newer, pip would quietly pick an ancient ziro that never declared a limit.
find_python() {
  local candidates="${ZIRO_PYTHON:-} python3.14 python3.13 python3.12 python3.11 python3 python"
  for c in $candidates; do
    [ -n "$c" ] || continue
    command -v "$c" >/dev/null 2>&1 || continue
    if "$c" -c 'import sys; raise SystemExit(0 if (3, 11, 9) <= sys.version_info < (3, 15) else 1)' 2>/dev/null; then
      command -v "$c"
      return 0
    fi
  done
  return 1
}

# Name the shell rc file we would tell the user to edit.
rc_file() {
  case "${SHELL##*/}" in
    zsh)  printf '%s' "$HOME/.zshrc" ;;
    bash) [ -f "$HOME/.bash_profile" ] && printf '%s' "$HOME/.bash_profile" || printf '%s' "$HOME/.bashrc" ;;
    fish) printf '%s' "$HOME/.config/fish/config.fish" ;;
    *)    printf '%s' "$HOME/.profile" ;;
  esac
}

main() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --uninstall) uninstall; exit 0 ;;
      --version)   ZIRO_VERSION="${2:-}"; [ -n "$ZIRO_VERSION" ] || die "--version needs a value"; shift 2 ;;
      --testpypi)  ZIRO_INDEX_URL="https://test.pypi.org/simple/"; shift ;;
      --help|-h)   usage; exit 0 ;;
      *)           die "unknown option: $1  (try --help)" ;;
    esac
  done

  say ""
  say "  ${BOLD}${LIME}Ziro${RESET} installer"
  say ""

  step "Looking for Python $MIN_PY to $MAX_PY"
  local py
  if ! py="$(find_python)"; then
    die "no Python $MIN_PY to $MAX_PY found on PATH. Newer versions do not work yet.
  Install it from https://www.python.org/downloads/ (or your package manager),
  then run this script again. Set ZIRO_PYTHON=/path/to/python to force one."
  fi
  say "    $py ($("$py" -c 'import platform; print(platform.python_version())'))"

  # Build in a staging directory and rename it into place once the version is
  # known. Nothing under versions/ is ever a partial install, and asking for the
  # latest release does not require resolving its number up front.
  step "Building the environment"
  mkdir -p "$VERSIONS_DIR"
  rm -rf "$STAGING_DIR"
  "$py" -m venv "$STAGING_DIR" || die "could not create a virtual environment.
  On Debian and Ubuntu this usually means the venv module is missing:
    sudo apt install python3-venv"

  local sbin spy
  sbin="$(venv_bin_dir "$STAGING_DIR")" || die "the environment looks broken: no bin/ in $STAGING_DIR"
  spy="$(venv_exe "$sbin" python)" || die "the environment looks broken: no interpreter in $sbin"

  step "Installing ziro"
  # A pinned version pins ziro-core too: the ziro wheel requires it unversioned,
  # so the resolver would otherwise pair it with the newest one on either index.
  local spec=(ziro)
  [ -n "$ZIRO_VERSION" ] && spec=("ziro==$ZIRO_VERSION" "ziro-core==$ZIRO_VERSION")

  "$spy" -m pip install --upgrade --quiet --disable-pip-version-check pip \
    || warn "could not upgrade pip in the environment; continuing"

  # ZIRO_INDEX_URL contributes just our two project pages, never a full index:
  # with --testpypi that would let anyone who squats a dependency name there (TestPyPI
  # uploads are unreviewed) win the resolve with a higher version. This matches
  # what `ziro upgrade` does (ziro_cli/cli/upgrade.py).
  local own="${ZIRO_INDEX_URL%/}"
  local index_args=(--index-url "$ZIRO_EXTRA_INDEX"
                    --find-links "$own/ziro/" --find-links "$own/ziro-core/")
  if ! "$spy" -m pip install --disable-pip-version-check \
      "${index_args[@]}" \
      "${spec[@]}"; then
    rm -rf "$STAGING_DIR"
    die "pip could not install ${spec[*]}"
  fi

  local installed
  if ! installed="$("$spy" -c 'from importlib.metadata import version; print(version("ziro"))')"; then
    rm -rf "$STAGING_DIR"
    die "ziro was not importable after install"
  fi

  local target="$VERSIONS_DIR/$installed"
  rm -rf "$target"
  mv "$STAGING_DIR" "$target"
  local tbin tpy
  tbin="$(venv_bin_dir "$target")" || die "the install left no bin/ in $target"
  tpy="$(venv_exe "$tbin" python)" || die "the environment looks broken: no interpreter in $tbin"

  # A venv is not relocatable: pip baked the staging interpreter path into every
  # console script's shebang, and the mv above orphaned it. Reinstalling ziro from
  # inside the moved environment regenerates them with the final path. --no-deps
  # leaves the dependencies we already installed in place, so only the small ziro
  # wheel is refetched.
  "$tpy" -m pip install --force-reinstall --no-deps --quiet --disable-pip-version-check \
      "${index_args[@]}" "ziro==$installed" \
      || die "could not finalize the install in $target"

  venv_exe "$tbin" ziro >/dev/null || die "the install left no ziro entry point in $target"

  step "Pointing ziro at $installed"
  local live
  live="$(cat "$CURRENT_FILE" 2>/dev/null || true)"
  if [ -n "$live" ] && [ "$live" != "$installed" ]; then
    printf '%s' "$live" > "$PREV_FILE"
  fi
  printf '%s' "$installed" > "$CURRENT_FILE"

  # Keep the live version and one rollback target; everything older goes.
  local prev name
  prev="$(cat "$PREV_FILE" 2>/dev/null || true)"
  for env in "$VERSIONS_DIR"/*; do
    [ -d "$env" ] || continue
    name="$(basename "$env")"
    if [ "$name" != "$installed" ] && [ "$name" != "$prev" ]; then
      rm -rf "$env" && say "    removed the old environment for $name"
    fi
  done

  step "Linking into $ZIRO_BIN_DIR"
  mkdir -p "$ZIRO_BIN_DIR"
  for name in $SHIMS; do
    venv_exe "$tbin" "$name" >/dev/null || continue
    # A wrapper rather than a symlink: it is layout-agnostic (no .exe suffix
    # problem under Git Bash) and keeps the venv's python and pip off PATH.
    shim_body "$name" > "$ZIRO_BIN_DIR/$name"
    chmod +x "$ZIRO_BIN_DIR/$name"
    say "    $ZIRO_BIN_DIR/$name"
  done

  # The old single environment is dead once the shims resolve through the pointer.
  if [ -d "$LEGACY_VENV" ]; then
    step "Removing the old $LEGACY_VENV"
    rm -rf "$LEGACY_VENV" || warn "could not remove $LEGACY_VENV. It is no longer used."
  fi

  step "Verifying"
  [ -x "$ZIRO_BIN_DIR/ziro" ] || die "the ziro shim is missing from $ZIRO_BIN_DIR"
  say "    ziro $installed"

  say ""
  say "${GREEN}Installed ziro $installed${RESET}"
  say ""

  case ":$PATH:" in
    *":$ZIRO_BIN_DIR:"*)
      say "Run ${BOLD}ziro${RESET} to start. First launch walks you through setup."
      ;;
    *)
      local rc; rc="$(rc_file)"
      warn "$ZIRO_BIN_DIR is not on your PATH."
      say ""
      say "Add it, then open a new terminal:"
      say ""
      if [ "${SHELL##*/}" = "fish" ]; then
        say "  ${BOLD}fish_add_path $ZIRO_BIN_DIR${RESET}"
      else
        say "  ${BOLD}echo 'export PATH=\"$ZIRO_BIN_DIR:\$PATH\"' >> $rc${RESET}"
      fi
      say ""
      say "Or start it right now with the full path:"
      say ""
      say "  ${BOLD}$ZIRO_BIN_DIR/ziro${RESET}"
      ;;
  esac
  say ""
}

main "$@"
