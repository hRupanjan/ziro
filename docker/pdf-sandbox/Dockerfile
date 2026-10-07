# Sandbox image for run_shell in F10 `mode: sandbox`.
# Bakes the PDF toolchain so the container can run with --network none.
#
# Build:  docker build -t ziro-pdf:latest docker/pdf-sandbox
# Used by an agent's shell_policy.yaml (sandbox_image) when mode is sandbox.
FROM python:3.14-slim
# Keep pypdf in step with the pin in packages/ziro-core/pyproject.toml.
RUN pip install --no-cache-dir "pypdf>=6.13.3,<6.20.0" reportlab
WORKDIR /work
