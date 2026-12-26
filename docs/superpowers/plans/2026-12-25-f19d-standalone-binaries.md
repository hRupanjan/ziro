# F19d Standalone Binaries Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One downloadable `ziro` file per platform that needs no Python and upgrades and rolls back through the existing versioned layout.

**Architecture:** PyApp wraps a relocatable CPython with the release's wheels already installed. The file is placed at `versions/<v>/bin/ziro` and unpacks into `versions/<v>/env`, so the pointer, shims, pruning and rollback apply as they are. `ziro upgrade` gets a second way to produce a version: fetch and verify instead of build.

**Tech Stack:** PyApp v0.31.0 (Rust), python-build-standalone CPython 3.12, httpx, pytest, GitHub Actions, POSIX sh and PowerShell.

**Spec:** `docs/superpowers/specs/2026-12-25-standalone-binaries-design.md` (cited as "spec N.M"). Read it with this plan.

## Global Constraints

- Targets, exactly: `linux-x86_64`, `linux-aarch64`, `macos-arm64`, `windows-x86_64`. Asset name `ziro-<version>-<target>`, with `.exe` on Windows; checksums in `SHA256SUMS` (`<hex>  <name>` lines).
- Release URL base: `https://github.com/hRupanjan/ziro/releases/download/v<version>/`.
- A downloaded file is never executed or placed under its final name before its SHA-256 matches.
- Nothing under the live `versions/<current>` is written during an upgrade. The `binary` marker is written last, still in staging.
- The binary never runs pip against the interpreter it is running from, except through `/capability add`.
- Existing venv installs behave exactly as today; the current tests in `tests/test_upgrade_layout.py` pass unedited, apart from ones that compare the whole shim text.
- Build inputs are pinned by version and SHA-256 (PyApp source, Python archives).
- No em-dashes in user-facing text. `uv run mypy .` clean.
- Every task: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean.
- Prerequisites: F52 Task 2 (`installed_extras`, `_build(version, extras)`) merged before Task 3. `publish-binaries` (Task 4), Task 5 and Task 6 wait for #286: files of a private repository need a login.

## Review Focus

1. **The network drops halfway through a download.** Expected: exit 1, live version unchanged, no partial directory, and a retry works. Test: Task 3 `test_interrupted_download_leaves_nothing`.
2. **A release whose binary is missing for this platform.** Expected: a message naming the platform and version, not a traceback. Test: Task 3 `test_missing_asset_is_a_clear_error`.
3. **`ZIRO_HOME` with spaces or non-ASCII characters**, common in Windows user names. Expected: the shim passes the unpack directory intact. Test: Task 2 `test_shim_sets_unpack_dir_with_spaces` and `test_cmd_shim_is_ascii`; the Task 4 smoke test uses such a path and, on Windows, starts through the installed `ziro.cmd`.
4. **Rolling back from a binary to a venv version, then upgrading.** Expected: rollback works, and the upgrade builds a venv, because the running version decides the kind. Test: Task 3 `test_kind_follows_the_running_version`.
5. **Two terminals starting a new version for the first time together.** Expected: no half-unpacked environment. The upgrade starts the file once before flipping the pointer, so no user launch is the first. This holds for installed copies only: a file started from a download folder and killed while it unpacks stays broken until its directory is deleted, which Task 6 documents. Test: Task 3 `test_first_start_happens_before_the_flip`.
6. **The agent runs `python` or `pip` in its shell.** Expected: the user's own, not the one inside the binary. PyApp puts its Python first on `PATH`. Test: Task 1 `test_own_python_leaves_path`.

---

### Task 1: Build script

**Files:**
- Create: `scripts/build_binary.py`, `scripts/binary_inputs.json` (URL and SHA-256 of the PyApp source and of one Python archive per target)
- Modify: `packages/ziro-cli/src/ziro_cli/homes.py` (`main`, before anything starts a process)
- Test: `tests/test_build_binary.py`

**Interfaces:**
- Produces, in `build_binary.py`:
  - `TARGETS: tuple[str, ...]`; `host_target() -> str` (raises `SystemExit` on another platform)
  - `fetch(name: str, dest: Path) -> Path`: downloads an input and checks its SHA-256
  - `exec_spec() -> str`: `[project.scripts] ziro` from `packages/ziro-cli/pyproject.toml`
  - `pyapp_env(archive: Path, version: str) -> dict[str, str]`
  - CLI: `--wheels DIR --out DIR [--target T]`; writes `<out>/ziro-<version>-<target>[.exe]`

- [ ] **Step 1: Write the failing tests**

```python
def test_pyapp_env(tmp_path):
    env = pyapp_env(tmp_path / "py.tar.zst", "1.2.3")
    assert env["PYAPP_PROJECT_NAME"] == "ziro" and env["PYAPP_PROJECT_VERSION"] == "1.2.3"
    assert env["PYAPP_FULL_ISOLATION"] == env["PYAPP_SKIP_INSTALL"] == "1"
    assert env["PYAPP_SELF_COMMAND"] == "none"
    assert env["PYAPP_EXEC_SPEC"] == exec_spec()
def test_own_python_leaves_path(monkeypatch): ...                # env/python/bin, or python and python\Scripts; a venv's PATH is untouched
def test_exec_spec_matches_the_console_script(): ...
def test_fetch_rejects_a_bad_checksum(tmp_path, monkeypatch): ...  # raises, dest does not exist
def test_inputs_cover_every_target(): ...                          # json keys == TARGETS, each sha is 64 hex chars
```

- [ ] **Step 2: Run** `uv run pytest tests/test_build_binary.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Use `install_only` archives, the x86_64 baseline (not v3). Install wheels with `uv pip install --python <unpacked python> --only-binary :all: <ziro wheel> <ziro-core wheel>`. Set `PYAPP_DISTRIBUTION_PYTHON_PATH` to `python/bin/python3` (`python\python.exe` on Windows) and the matching `PYAPP_DISTRIBUTION_SITE_PACKAGES_PATH`. Remove `__pycache__` before packing. When ziro runs as a binary, `main` removes the interpreter's own directory (and `Scripts`) from `os.environ["PATH"]`; otherwise `pip install` in the agent's shell changes the live ziro.
- [ ] **Step 4: Run** the tests, then build for real on Linux: `uv build --all-packages && uv run python scripts/build_binary.py --wheels dist --out dist-bin`. Expected: `ziro --help` works from the file with `PATH` holding no Python. Record file size, unpacked size and both start times in the PR; compare with the estimate in spec 2.
- [ ] **Step 5: Commit** `build: single-file ziro through PyApp`.

### Task 2: The layout accepts a binary version

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/install_layout.py`
- Modify: `apps/web/public/install.sh` (`shim_body`), `apps/web/public/install.ps1` (its shim text)
- Test: `tests/test_upgrade_layout.py`

**Interfaces:**
- Produces, in `install_layout`:
  - `BINARY_MARKER = "binary"`
  - `is_binary(version: str) -> bool`: the marker file exists
  - `unpack_dir(version: str) -> Path`: `versions/<v>/env`
  - `binary_python(version: str) -> Path`: `env/python/bin/python3`, on Windows `env\python\python.exe`
  - `is_usable(version)`: the `ziro` executable exists and (`python_exe(env)` exists or `is_binary(version)`)

- [ ] **Step 1: Write the failing tests**

```python
def test_binary_version_is_usable(home): ...           # bin/ziro + marker, no python -> True
def test_binary_without_marker_is_not_usable(home): ...
def test_venv_version_is_not_binary(home): ...
def test_rollback_from_binary_to_venv(home, capsys): ...
def test_prune_removes_the_unpacked_environment(home): ...
def test_shim_sets_unpack_dir_with_spaces(tmp_path): ...  # run the sh shim with ZIRO_HOME="<tmp>/a b"; a fake bin/ziro prints $PYAPP_INSTALL_DIR_ZIRO
def test_cmd_shim_is_ascii(): ...                         # the default home is written as %USERPROFILE%\.ziro, in install.ps1 and in the library
def test_install_script_shims_match_the_library(): ...    # the line is present in install.sh and install.ps1
```

- [ ] **Step 2: Run** `uv run pytest tests/test_upgrade_layout.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** Shim lines, after the version is read: sh `export PYAPP_INSTALL_DIR_ZIRO="$ZIRO_ROOT/versions/$ZIRO_VER/env"`; cmd `set "PYAPP_INSTALL_DIR_ZIRO=%ZIRO_ROOT%\versions\%ZIRO_VER%\env"`. `install.ps1` writes the shim as ASCII, so a user name such as Jörg becomes `J?rg` and the shim points nowhere, today as well. Write `%USERPROFILE%\.ziro` for the default home. A custom `ZIRO_HOME` with other than ASCII characters is refused on Windows with one line that says so. Shims from older installs lack the line; they only ever run venv versions, because the kind follows the running version and only the installer switches it.
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit** `feat(install): binary versions in the versioned layout`.

### Task 3: `ziro upgrade` for binaries

**Files:**
- Create: `packages/ziro-cli/src/ziro_cli/cli/binary_release.py`
- Modify: `packages/ziro-cli/src/ziro_cli/cli/upgrade.py` (`_install`, `main`), `packages/ziro-core/src/ziro/core/update_check.py`
- Test: `tests/test_binary_release.py`, `tests/test_upgrade_layout.py`, `tests/test_update_check.py`

**Interfaces:**
- Consumes: Task 2's layout functions; F52's `installed_extras()`.
- Produces, in `binary_release.py`:
  - `class BinaryError(RuntimeError)`
  - `target() -> str`: raises `BinaryError(f"There is no ziro binary for {system}-{machine}.")`
  - `latest_release(client: httpx.Client) -> str | None`, in `core/update_check.py` so that the update badge can use it too, with a cache of its own: the package index gets a version at tag time, before a binary exists, and the badge would offer what `ziro upgrade` cannot install. Follows `https://github.com/hRupanjan/ziro/releases/latest` and reads the tag from the final URL
  - `install(version: str, extras: tuple[str, ...], client: httpx.Client) -> Path`: spec 5.3 steps 2 and 3, then the rename to `versions/<v>`
- In `upgrade.py`: `_running_binary() -> bool` is `"PYAPP" in os.environ and sys.prefix == sys.base_prefix`. The prefix check matters because `PYAPP` is inherited by child processes, so a venv `ziro` started from a binary `ziro` would otherwise be mistaken for one.

- [ ] **Step 1: Write the failing tests** with `httpx.MockTransport` and a fake `subprocess.run`:

```python
def test_install_verifies_then_marks(home): ...          # file at bin/ziro, executable, marker present
def test_bad_checksum_is_never_executed(home): ...       # BinaryError; subprocess.run not called; no versions/<v>
def test_interrupted_download_leaves_nothing(home): ...  # transport raises mid-stream; no version dir and no .staging-*
def test_missing_asset_is_a_clear_error(home): ...       # 404 -> "ziro 9.9.9 has no binary for linux-x86_64. A new release may still be building."
def test_first_start_happens_before_the_flip(home): ...  # run([... "--help"]) with PYAPP_INSTALL_DIR_ZIRO set, current unchanged at that moment
def test_failed_first_start_removes_the_version(home): ...
def test_extras_are_reinstalled(home): ...               # [binary_python(v), "-m", "pip", "install", "ziro[voice-local]==<v>"]
def test_guardrails_extra_downloads_spacy_model(home): ...  # as F52 Task 2 does; a failed download prints the command and the upgrade continues
def test_kind_follows_the_running_version(home): ...     # _running_binary() False -> _build called; True -> install called
def test_unmanaged_binary_prints_the_url(home, capsys): ...  # exit 2, no pip, message has the releases URL
def test_inherited_pyapp_in_a_venv_is_not_a_binary(monkeypatch): ...
def test_retry_after_a_killed_upgrade(home): ...         # an unmarked versions/<v> and old staging are there; the retry works
def test_embedded_archive_is_deleted(home): ...          # after a good and after a failed first start
def test_badge_uses_the_release_for_a_binary(): ...
def test_latest_release_reads_the_redirect(): ...
```

- [ ] **Step 2: Run** both files. Expected: FAIL.
- [ ] **Step 3: Implement.** Clear old staging first. Stream to `versions/.staging-<v>/` while hashing (`follow_redirects=True`, since GitHub answers with a redirect; the mock transport redirects too), compare, `chmod 0o755`. The first start with `PYAPP_INSTALL_DIR_ZIRO=<staging>/env`, the extras and the marker all happen in staging. Then move an existing `versions/<v>` aside, rename staging to it, and delete the old one: a kill before that leaves the live version whole, and `os.replace` onto a directory with files fails. PyApp also keeps a copy of its archive under `<its cache>/distributions` and never deletes it; note what is there before the first start and delete the file it added, whether the start worked or not. A truncated copy would break every retry. Give the first start a 300 s timeout (Windows needed up to 39 s in #255). Wrap everything after the staging directory exists in the same `except BaseException` cleanup that `_build` uses. Errors print the "Your install is untouched" line `_install` already has.
- [ ] **Step 4: Run** again. Expected: PASS.
- [ ] **Step 5: Commit** `feat(upgrade): fetch, verify and switch binary versions`.

### Task 4: Release job and smoke tests

**Files:**
- Modify: `.github/workflows/release.yml`
- Create: `scripts/smoke_binary.py`
- Modify: `docs/RELEASING.md`

**Interfaces:**
- Produces: `smoke_binary.py <file>` exits non-zero on the first failed check. It copies the file into a temporary `ZIRO_HOME` whose path contains a space and a non-ASCII letter, with a `PATH` that has no Python.

- [ ] **Step 1: Write the smoke script.** Checks: `--help` exits 0; `config doctor --json` exits 0; `-p "hi"` against the scripted OpenAI-compatible server from `tests/e2e/hermetic` prints its reply; a second start takes under 10 s; a shell command does not find `python3` inside `env/`; on Windows, `CTRL_BREAK_EVENT` ends the process tree within 10 s, and closing the console leaves no child. Where the runner allows it, run with the network blocked except to the scripted server.
- [ ] **Step 2: Run it** on the Linux file from Task 1. Expected: exit 0.
- [ ] **Step 3: Add the `binaries` job**: `needs: build`; runs on `release` events and `workflow_dispatch`; matrix `ubuntu-latest`, `ubuntu-24.04-arm`, `macos-15`, `windows-latest`; `fail-fast: false`. GitHub no longer has `macos-14`; set `MACOSX_DEPLOYMENT_TARGET=14.0` for the wheel install and the PyApp build, so macOS 14 still works. Build the Linux files inside a `manylinux_2_28` container so the PyApp launcher does not need a newer glibc than the wheels. Steps: download `dist`, build, smoke, upload as a workflow artifact.
- [ ] **Step 4: Add `publish-binaries`**: `needs: binaries`, only on `release` events, and also when one platform failed: it publishes the files that passed their smoke test, and the job of the failed platform stays red. With no file it fails. It has permissions `contents: write`, `id-token: write`, `attestations: write`. It writes `SHA256SUMS` over all files, attests them, and uploads with `gh release upload --repo "$GITHUB_REPOSITORY"`. It checks out no code and runs no repo script, like the `pypi` job. `pypi` does not depend on it.
- [ ] **Step 5: Verify** with one `workflow_dispatch` run. Expected: four green smoke tests and four artifacts. Record sizes and first-run times in the PR.
- [ ] **Step 6: Commit** `ci(release): build, smoke-test and publish binaries`.

### Task 5: Install scripts

**Files:**
- Modify: `apps/web/public/install.sh`, `apps/web/public/install.ps1`
- Test: `tests/test_install_script_binary.py` (POSIX only)

- [ ] **Step 1: Write the failing tests.** Run `install.sh` with `bash`, a temporary `HOME`, and a local HTTP server that serves a fake binary (a shell script that creates its unpack directory) and `SHA256SUMS`, reached through `ZIRO_BINARY_URL`, a new override documented beside `ZIRO_INDEX_URL`:

```python
def test_binary_install_needs_no_python(): ...        # PATH without python; the shim runs the fake file
def test_bad_checksum_stops(): ...                    # exit 1, no current pointer
def test_reinstall_over_a_venv_keeps_rollback(): ...  # previous == the old venv version
def test_stale_helper_shims_are_removed(): ...        # our ziro-once and manage-agents go; an unrelated file stays
def test_no_python_error_mentions_binary(): ...       # output contains "--binary"
def test_unsupported_platform_is_named(): ...         # fake uname -m riscv64
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** `--binary` / `ZIRO_BINARY=1` and `-Binary`. Resolve the version from the `releases/latest` redirect or `--version`. Check with `sha256sum` or `shasum -a 256`, and `Get-FileHash` on Windows. Follow Task 3: everything in staging, the leftover archive deleted, then the rename. Share the existing pointer, prune, shim and PATH-advice code; branch only where the environment is made.
- [ ] **Step 4: Run** again; run `install.ps1 -Binary` by hand on Windows. Expected: PASS, and a working `ziro`.
- [ ] **Step 5: Commit** `feat(install): --binary for machines without Python`.

### Task 6: Documentation and the manual pass

**Files:** Modify: `apps/docs/installation.mdx`, `README.md` and its copy `packages/ziro-cli/README.md`, `docs/RELEASING.md`, `AGENTS.md` (the "never upgrade in place" gotcha gains the binary form).

- [ ] **Step 1:** Document supported platforms, size, the first-run delay for a file started directly, which directory to delete per OS when that first run was interrupted, the limits in spec 5.6, and `gh attestation verify <file> --repo hRupanjan/ziro`.
- [ ] **Step 2:** On Linux, macOS and Windows, by hand: install, chat, `/capability add voice-local`, upgrade to a second test release, confirm voice is still there, `--rollback`, `--uninstall`. Record results in the PR; list any OS that was not run.
- [ ] **Step 3: Commit** `docs: standalone binaries`.
