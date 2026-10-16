# Linux dev environment matching CI (Python 3.12, uv). Debian bookworm base.
FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.12.23 /uv /uvx /usr/local/bin/

# sounddevice (voice extra) loads libportaudio at import time. The base image's
# Yarn apt source has an expired key that fails `apt-get update`; Node comes
# from the feature instead.
RUN rm -f /etc/apt/sources.list.d/yarn.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends libportaudio2 \
    && rm -rf /var/lib/apt/lists/*

# e2e tests drive the TUI through microsoft/tui-test (formerly shell-use). The
# harness needs >= 0.1.0 (`key press`, `expect text --timeout`). The release is not
# immutable, so each arch's tarball hash is pinned too.
ARG TARGETARCH
ARG TUI_TEST_VERSION=0.1.0
ARG TUI_TEST_SHA256_AMD64=c7096f55a1cdb58c46bc4bdb27f8b5e246f07a5324a904c5ccd1b0351df0466b
ARG TUI_TEST_SHA256_ARM64=0ca5ade3c404ea69434362d93b2827025f81fe0147751d7e0d15578844f6b683
RUN case "${TARGETARCH}" in \
        amd64) arch=x86_64; sha="${TUI_TEST_SHA256_AMD64}" ;; \
        arm64) arch=aarch64; sha="${TUI_TEST_SHA256_ARM64}" ;; \
        *) echo "no tui-test build for ${TARGETARCH}" >&2; exit 1 ;; \
    esac \
    && curl -fsSL -o /tmp/tui-test.tar.gz "https://github.com/microsoft/tui-test/releases/download/${TUI_TEST_VERSION}/tui-test-${arch}-unknown-linux-gnu.tar.gz" \
    && echo "${sha}  /tmp/tui-test.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/tui-test.tar.gz --no-same-owner -C /usr/local/bin tui-test \
    && rm /tmp/tui-test.tar.gz \
    && tui-test --version
