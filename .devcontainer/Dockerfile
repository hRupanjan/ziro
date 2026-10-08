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
