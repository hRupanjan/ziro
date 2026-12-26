# F19d Standalone binaries: one file, no Python needed: design

Status: draft for approval (2026-12-25).
Issue: [#207](https://github.com/hRupanjan/ziro/issues/207) (F19d).
Plan: [2026-12-25-f19d-standalone-binaries.md](../plans/2026-12-25-f19d-standalone-binaries.md).
Depends on: PR [#255](https://github.com/hRupanjan/ziro/pull/255) (capability
installs inside a PyApp build, merged) and F52 Task 2. Blocked for the public by the repo going
public (#286): assets of a private repository need a GitHub login.
Related: F52 [modular install](2026-12-25-modular-install-design.md).

## 1. Intent

Someone without Python, or with the wrong one, downloads one file and gets the
same `ziro` as everyone else, including upgrades and rollback.

## 2. What is true today

- **There is no binary build.** `release.yml` builds wheels and publishes to
  TestPyPI on a `v*` tag and to PyPI on a GitHub Release. No PyInstaller spec or
  PyApp script exists in the repo. #255 describes PyApp as a replacement for
  "the PyInstaller single-file build"; that build was a local evaluation.
- **The original blocker is gone.** The 2026-07-03 replan deferred binaries
  because the planned PyInstaller spec excluded torch while RAG needed it (C4).
  Torch has since left the tree.
- **The install scripts stop without Python 3.11.9+** (`install.sh`, `die "no
  Python ..."`). That is the person this feature is for.
- **Installs are versioned.** `~/.ziro/versions/<v>/` holds a venv, `current`
  names the live one, shims resolve the pointer on each launch, and
  `ziro upgrade` builds the next version beside it
  (`ziro/core/install_layout.py`, `ziro_cli/cli/upgrade.py`). Nothing that is
  running is ever rewritten, because Windows locks a running image.
- **A PyApp build would break that rule.** Its private Python is outside
  `versions/`, so `_is_managed()` is false and `ziro upgrade` runs pip in place
  against the environment it is running from.

Measurements from #255 (launch to the setup screen):

| | Linux | Windows |
|---|---|---|
| PyApp, first run (unpack) | 7.9 s | `--help` 36 to 39 s |
| PyApp, later runs | 1.37 to 1.54 s | 1.10 to 1.23 s |
| venv | 1.47 to 1.77 s | 0.95 to 1.10 s |
| PyInstaller onefile | 4.27 to 4.55 s | 2.7 to 7.8 s |

Size, estimated here on Linux x86_64: site-packages is 448 MB installed and
133 MB compressed with zstd at its default level; a Python 3.12 runtime is 112 MB
unpacked. Expect a download of roughly 150 to 180 MB and about 560 MB on disk.
Not measured on a real build.

**Platforms are limited by wheels.** `onnxruntime` publishes for macOS arm64
(14 or newer), Linux glibc 2.28+ on x86_64 and arm64, and Windows. There is no
Intel Mac or musl wheel, so there is no full binary for either.

## 3. Requirements

1. One file per platform: `linux-x86_64`, `linux-aarch64`, `macos-arm64`,
   `windows-x86_64`. It needs no Python, and no network to reach the setup
   screen.
2. Same features as `pip install ziro`. Model files download on first use, as
   today.
3. Installed through the install script, it lives in the versioned layout:
   `ziro upgrade`, `--version`, `--rollback` and `--list` work, and nothing
   running is overwritten.
4. Run directly from a download folder it works, and `ziro upgrade` says how to
   update instead of running pip on itself.
5. `/capability add voice-local` works, and survives an upgrade.
6. A download is checked against a published SHA-256 before it is run.
7. Built in CI from the same wheels the release publishes.

Non-goals: replacing pip, pipx or the venv install as the default; Homebrew,
winget, deb or MSI packages; Intel Mac and Alpine binaries; bundling model
files; `ziro-once` and `manage-agents` as separate binaries; delta updates.

Anti-goals (failure even if it technically works):

- An interrupted upgrade leaves no working `ziro`.
- A downloaded file runs before its checksum is verified.
- The binary behaves differently from the wheel of the same version.

## 4. Approaches

| | Approach | Trade-off |
|---|---|---|
| A | **PyApp with the full environment embedded, installed into `versions/<v>/`.** | Real CPython and unmodified packages, so extras, `sys.executable -m ...` children and native libraries work. Later launches match a venv. First run unpacks for 8 to 40 s; the installer absorbs that. |
| B | PyInstaller or Nuitka. | No unpacked copy to manage, but onefile unpacks on *every* launch (2.7 to 7.8 s). `sys.executable` is not a Python, so the spaCy, Piper and pip children break, and `/capability add` is impossible (`can_pip` refuses `frozen`). |
| C | A PyApp bootstrapper that downloads ziro from PyPI on first run. | A few MB. Needs the network and pip at first launch, and a yanked or squatted dependency can change what a given binary installs. |
| D | An archive of a relocatable Python plus packages, unpacked by the script. | Uses the layout as is, with no Rust step. Not one file: a user without the script must unpack it and find an entry point. |

**Recommended: A.** #255 already proved it on Linux and Windows. D is the
fallback if PyApp becomes unmaintained: the embedded archive is the same.

## 5. Design

### 5.1 Build

`scripts/build_binary.py --wheels dist/ --target <target> --out <dir>`:

1. Download the pinned `python-build-standalone` 3.12 `install_only` archive for
   the target, check its SHA-256, unpack it. Use that archive, not a
   `uv python` install: uv marks its interpreters as externally managed, which
   would block capability installs. On x86_64 use the baseline variant, not v3,
   so older CPUs work.
2. Install the release's `ziro` and `ziro-core` wheels into it with
   `--only-binary :all:`.
3. Pack it as `.tar.zst` and build PyApp (pinned `v0.31.0`, source checksum
   verified) around it.

| PyApp option | Value | Why |
|---|---|---|
| `PYAPP_DISTRIBUTION_PATH` | the archive | embeds it, no download at run time |
| `PYAPP_FULL_ISOLATION`, `PYAPP_SKIP_INSTALL` | `1` | run the embedded environment as is |
| `PYAPP_EXEC_SPEC` | the `ziro` console script's target | read from `packages/ziro-cli/pyproject.toml`, because #293 changed it to `ziro_cli.homes:main` |
| `PYAPP_SELF_COMMAND` | `none` | `self update` would bypass the layout, and `ziro self` stays free |

### 5.2 Layout

```
~/.ziro/versions/0.9.0/
  bin/ziro        the downloaded file   (Scripts\ziro.exe on Windows)
  binary          marker, written last
  env/            what it unpacks
```

- The shims already run `versions/<current>/bin/ziro`, so they need one new
  line: set `PYAPP_INSTALL_DIR_ZIRO` to `versions/<current>/env`. PyApp reads
  that variable at run time. A venv version ignores it.
- Because `env/` is inside `versions/`, `sys.prefix` is too, and
  `_is_managed()` is true without a change. PyApp also leaves a copy of its
  archive in its own cache, outside `versions/`; the installer and the upgrade delete
  it after the first start, so pruning a version then removes everything.
- `is_usable(v)` accepts a version that has the `ziro` executable and either a
  Python (venv) or the `binary` marker.
- Both kinds can sit side by side, so rolling back from a binary to a venv
  version works.

### 5.3 Upgrade

`ziro upgrade` keeps the kind of the version it runs from. For a binary:

1. Resolve the version. Without `--version` it is the latest GitHub Release, not
   the package index: the index gets a version at tag time, before any binary
   exists.
2. Stream `ziro-<v>-<target>` into `versions/.staging-<v>/`, compare with
   `SHA256SUMS`, make it executable.
3. Still in staging, start it once with `--help` so the slow unpack happens now,
   re-install carried extras into `env/` (F52 5.5), and write the marker.
4. Rename the directory to `versions/<v>/`, replacing a leftover one, flip
   `current`, prune. A failure or a kill before the rename leaves the live version
   alone, and a retry works.

A binary run outside the layout (PyApp sets `PYAPP`, and the prefix is not under
`versions/`) prints the download URL and exits 2. It never runs pip on itself.

### 5.4 Install scripts

`install.sh --binary` and `install.ps1 -Binary` (or `ZIRO_BINARY=1`): detect the
platform, then do 5.3 in shell. When no suitable Python is found, the existing
error names this option. An unsupported platform gets one line saying so.
Installing this way removes our own `ziro-once` and `manage-agents` shims, which
a binary version has no target for.

### 5.5 Release

A `binaries` job in `release.yml` runs on each published Release after the
`build` job, on native runners for the four targets. It builds from the `dist`
artifact, smoke-tests, and uploads the files and `SHA256SUMS` to the Release. It
also creates a GitHub build attestation. A failed binary holds back neither PyPI
nor the other platforms.

### 5.6 Limits, stated in the docs

- Files are not code-signed at first. `curl` does not set the macOS quarantine
  flag, so the install script is unaffected; a file downloaded in a browser will
  be blocked by Gatekeeper until allowed, and Windows SmartScreen will warn.
- `SHA256SUMS` comes from the same place as the file. It catches a broken
  download, not a compromised release; the attestation covers that and is
  checked by hand with `gh attestation verify`.
- PyApp puts its own Python first on `PATH`. Ziro removes it again at start, so shell
  commands see the user's Python.
- PyApp runs Python in isolated mode, so `PYTHONPATH` is ignored. A hook in
  `hooks.yaml` that names a Python callable reachable only through `PYTHONPATH`
  does not load.

## 6. Testing

- Unit: layout with binary versions, the fetch steps with a fake transport (bad
  checksum, 404, interrupted download, failed first start), rollback across
  kinds, shim text.
- CI smoke on each target, with no Python on `PATH` and the network blocked where
  the runner allows it: `--help`, a scripted `-p` turn against the hermetic model
  server, and `ziro config doctor`. On Windows also that Ctrl+C reaches ziro and
  that closing the terminal leaves no child process.
- One manual pass per OS before the first release: install, `/capability add
  voice-local`, upgrade, rollback, uninstall.

## 7. Decisions for the owner

1. **PyApp?** Recommended: yes (approach A). #255, which it needs, has merged.
2. **Is a download of about 150 to 180 MB acceptable?** Recommended: yes for the
   first release; it is what pip downloads today in pieces. A small binary
   without RAG would need the lean CLI that F52 recommends against.
3. **Code signing?** Recommended: ship unsigned with checksums and attestations,
   and sign once people use it. Signing needs an Apple Developer account and a
   Windows certificate, which only you can buy.
4. **Should the script use the binary by itself when Python is missing?**
   Recommended: no. Name the option in the error; it is a large download the
   user should choose.
5. **Where do files live before the repo is public?** Recommended: wait for
   #286. Until then the CI job keeps them as workflow artifacts.
