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

# e2e tests drive the TUI through `shell-use`, now published as microsoft/tui-test.
# Pinned to 0.1.0-beta.1: 0.1.0 renamed `press` and dropped `wait text`, which
# tests/e2e/harness.py uses. The release is not immutable, so each arch's tarball
# hash is pinned too.
ARG TARGETARCH
ARG TUI_TEST_VERSION=0.1.0-beta.1
ARG TUI_TEST_SHA256_AMD64=33f8b34a37438e96a58d685d24b51be258d144973c81e5b1132f25ac01fec89e
ARG TUI_TEST_SHA256_ARM64=aefa56083780151140623bf53b3ae7aeef5b0cc45e753236dec36bc83cbb5cb2
RUN case "${TARGETARCH}" in \
        amd64) arch=x86_64; sha="${TUI_TEST_SHA256_AMD64}" ;; \
        arm64) arch=aarch64; sha="${TUI_TEST_SHA256_ARM64}" ;; \
        *) echo "no tui-test build for ${TARGETARCH}" >&2; exit 1 ;; \
    esac \
    && curl -fsSL -o /tmp/tui-test.tar.gz "https://github.com/microsoft/tui-test/releases/download/${TUI_TEST_VERSION}/tui-test-${arch}-unknown-linux-gnu.tar.gz" \
    && echo "${sha}  /tmp/tui-test.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/tui-test.tar.gz --no-same-owner -C /usr/local/bin tui-test \
    && mv /usr/local/bin/tui-test /usr/local/bin/shell-use \
    && rm /tmp/tui-test.tar.gz \
    && shell-use --version
