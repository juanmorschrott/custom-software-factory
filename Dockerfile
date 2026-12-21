# Images are pinned by digest for reproducible builds. Dependabot bumps the FROM
# line; update the COPY --from digests with it.
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /usr/local/bin/uv
# Scans every diff before the factory pushes it (factory/secret_scan.py).
COPY --from=ghcr.io/gitleaks/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f /usr/bin/gitleaks /usr/local/bin/gitleaks
# bubblewrap + socat: the Agent SDK sandbox for the implementer's shell commands.
# libatomic1: needed by the Node.js binary copied below.
# Debian package versions are not pinned: the base image digest is.
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates curl \
    bubblewrap socat libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# --- Target toolchain -------------------------------------------------------
# Supported projects (docs/operations.md): Java 25 (the project's Maven wrapper
# brings Maven), Python 3.12 with uv (both above), Node.js LTS with npm.
COPY --from=eclipse-temurin:25-jdk@sha256:a3004be8af9de358fb952d3535a3c3475d16d32430b9dff29f91a6fb8f9c8677 /opt/java/openjdk /opt/java/openjdk
COPY --from=node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e /usr/local/bin/node /usr/local/bin/node
COPY --from=node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
ENV JAVA_HOME=/opt/java/openjdk PATH="/opt/java/openjdk/bin:$PATH"
# In the sandbox npm skips the Cypress binary: its host is not allowlisted, and
# e2e tests run in CI. (Maven's proxy bridge is installed below, with the user.)
ENV CYPRESS_INSTALL_BINARY=0
# uv uses the image's Python: it cannot download interpreters from the sandbox.
ENV UV_PYTHON_DOWNLOADS=never
# ----------------------------------------------------------------------------

# The Agent SDK's bundled CLI refuses some modes as root: run as a normal user.
# The build caches must exist up front: the sandbox can only grant write access
# to existing paths (config.yaml: sandbox.writable_paths).
RUN useradd --create-home --uid 1000 factory \
    && mkdir -p /workspaces /home/factory/.m2 /home/factory/.npm /home/factory/.cache/uv \
    && chown -R factory /workspaces /home/factory
# Maven reaches its registry through the sandbox proxy (see the file).
COPY --chown=1000:1000 docker/mavenrc /home/factory/.mavenrc
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY factory ./factory
RUN uv sync --locked --no-dev && chown -R factory:factory /app

USER 1000:1000
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
CMD ["factory", "run"]
