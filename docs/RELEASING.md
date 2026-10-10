# Releasing `ziro`, `ziro-core` and `ziro-cli`

Every release publishes **three packages in lockstep** from the same `v*` tag:
`ziro` (a code-free meta-package that owns the console scripts), `ziro-core`
(the engine SDK, `pip install ziro-core`) and `ziro-cli` (the CLI/TUI
front-end). The `ziro` wheel **depends on** both members, so every publish is
mandatory; never skip one. Version is **derived
from the git tag** (hatch-vcs) — no manual `pyproject.toml` bump. Publishing uses
**PyPI Trusted Publishing** (OIDC): GitHub Actions proves its identity to PyPI, so
there are **no API tokens stored anywhere**.

Two stages, gated on TestPyPI (see `.github/workflows/release.yml`):

| Trigger | Publishes to | Purpose |
|---|---|---|
| push a tag `v*` | **TestPyPI** | smoke-test the real artifact |
| publish a GitHub Release | **PyPI** | promote to production |

---

## One-time setup (do this once, ever)

### 1. Create the GitHub environments

Repo → **Settings → Environments** → New environment. Create two:

- `pypi`
- `testpypi`

(Optionally add a required-reviewer protection rule on `pypi` so a human approves
every production publish.)

### 2. Register the Trusted Publisher on (Test)PyPI

The project doesn't exist yet, so use **pending publishers** — they mint the
project on first publish.

**PyPI** → https://pypi.org/manage/account/publishing/ → *Add a pending publisher*:

| Field | Value |
|---|---|
| PyPI Project Name | `ziro` |
| Owner | `hRupanjan` |
| Repository name | `ziro` |
| Workflow name | `release.yml` |
| Environment name | `pypi` |

**ziro-core** and **ziro-cli** (one-time, same page) — repeat *Add a pending
publisher* with the identical Owner/Repository/Workflow/Environment values but
**PyPI Project Name = `ziro-core`**, then again with **`ziro-cli`**. Each PyPI
project needs its own publisher entry even though they share one workflow.

**TestPyPI** → https://test.pypi.org/manage/account/publishing/ → same three
entries (`ziro`, `ziro-core` and `ziro-cli`), but **Environment name = `testpypi`**.

That's it — no secrets to paste. OIDC handles auth.

---

## Cutting a release

Releases are cut from a **green `master`**. Version = the tag (drop-in `vX.Y.Z`).

```bash
# 0. make sure master is green locally
git switch master && git pull
uv sync && pytest tests/ && mypy .

# 1. verify the build resolves the version you expect
git tag v0.2.0
uv build            # -> dist/ziro-0.2.0.tar.gz + ziro-0.2.0-...whl
#    (delete + retag if the version is wrong: git tag -d v0.2.0)

# 2. push the tag  -> CI builds + publishes to TestPyPI
git push origin v0.2.0
```

**Smoke-test from TestPyPI.** TestPyPI has no torch/langchain, so deps resolve
from real PyPI. Take only our own project pages from TestPyPI (`--find-links`),
never the whole index: TestPyPI uploads are unreviewed, and with it as an index
anyone squatting a dependency name there wins the resolve. Pin `ziro-core` and
`ziro-cli` along with `ziro`: the `ziro` wheel requires them unversioned, so
pinning `ziro` alone can pair it with newer members from prod PyPI.

```bash
# managed install (from the install script): builds beside the live version
ziro upgrade --version 0.2.0
ziro upgrade --rollback            # back to the previous version

# or side by side with a stable install, as `ziro-beta`
pipx install --suffix=-beta --pip-args="--find-links https://test.pypi.org/simple/ziro/ \
  --find-links https://test.pypi.org/simple/ziro-core/   --find-links https://test.pypi.org/simple/ziro-cli/"   ziro==0.2.0 ziro-core==0.2.0 ziro-cli==0.2.0
ziro-beta --help
pipx uninstall ziro-beta
```

**Smoke-test `ziro-core` as an SDK** (same `--find-links` trick):

```bash
uv run --isolated --no-project \
  --find-links https://test.pypi.org/simple/ziro-core/ \
  --with ziro-core==0.2.0 \
  python -c "import ziro; print('ziro-core OK')"
```

**Promote to PyPI** — create the GitHub Release on that tag:

```bash
gh release create v0.2.0 --generate-notes    # or use the GitHub web UI
```

Publishing the Release fires the `pypi` job → the same version lands on PyPI.

---

## Installing / updating the CLI (end users)

```bash
pipx install ziro                 # base install (text core + RAG stack)
pipx install "ziro[all]"          # + local guardrails + voice backends
pipx upgrade ziro                 # pull the latest release
pipx install ziro==0.2.0          # pin a version
```

`pipx` puts `ziro`, `ziro-once`, and `manage-agents` on your PATH in an isolated
venv — exactly like `claude`. After install:

```bash
ziro --user <USER_ID>
```

> **Heads-up on size:** the base install pulls the RAG stack (onnxruntime,
> tokenizers, faiss; no torch), and the first run downloads the embeddings and
> reranker ONNX models (~90 MB each). That's intentional: RAG works out of the box. Guardrails/voice
> stay opt-in via `[all]` or `ziro capability add <name>` after install.

---

## Versioning notes (hatch-vcs)

- Tag `v0.2.0` → wheel version `0.2.0`. The leading `v` is stripped.
- An **untagged** working tree builds a dev version like `0.2.0.dev3+g<sha>` —
  fine locally, never published.
- `ziro.__version__` and `importlib.metadata.version("ziro")` both report the
  built version (stamped into the gitignored `ziro/_version.py` at build time).
- Pre-releases: tag `v0.2.0rc1` → lands on TestPyPI as a pre-release; PyPI only
  gets it if you cut a GitHub Release marked *pre-release*.

## Adding more workspace packages later

`uv build --all-packages` builds **every** `packages/*` member, and the publish
jobs upload everything in `dist/` — so a new package (e.g. `ziro-gateway`)
ships automatically on the next tag. Per new package, the only one-time step is
registering its pending publisher on PyPI + TestPyPI (same table as above, new
project name). To keep a member **private**, either switch the build step to
explicit `--package` flags, or give the member the
`Private :: Do Not Upload` trove classifier so PyPI rejects it server-side.
