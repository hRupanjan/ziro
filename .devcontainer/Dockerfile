# Linux dev environment matching CI (ubuntu, Python 3.12, uv).
FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

# sounddevice (voice extra) loads libportaudio at import time. The base image's
# Yarn apt source has an expired key that fails `apt-get update`; Node comes
# from the feature instead.
RUN rm -f /etc/apt/sources.list.d/yarn.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends libportaudio2 \
    && rm -rf /var/lib/apt/lists/*

# e2e tests drive the TUI through `shell-use`, now published as microsoft/tui-test.
# Pinned to 0.1.0-beta.1: 0.1.0 renamed `press` and dropped `wait text`, which
# tests/e2e/harness.py uses.
ARG TUI_TEST_VERSION=0.1.0-beta.1
RUN curl -fsSL "https://github.com/microsoft/tui-test/releases/download/${TUI_TEST_VERSION}/tui-test-x86_64-unknown-linux-gnu.tar.gz" \
    | tar -xz -C /usr/local/bin tui-test \
    && mv /usr/local/bin/tui-test /usr/local/bin/shell-use
