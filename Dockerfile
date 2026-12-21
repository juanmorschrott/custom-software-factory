FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

# --- Target toolchain -------------------------------------------------------
# What the implementer needs to build and test the target repo. The default
# target (api-rest) is Java 25 + Maven wrapper + Node. Change it for your stack.
COPY --from=eclipse-temurin:25-jdk /opt/java/openjdk /opt/java/openjdk
COPY --from=node:24-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:24-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
ENV JAVA_HOME=/opt/java/openjdk PATH="/opt/java/openjdk/bin:$PATH"
# ----------------------------------------------------------------------------

# The Agent SDK's bundled CLI refuses some modes as root: run as a normal user.
RUN useradd --create-home --uid 1000 factory && mkdir /workspaces && chown factory /workspaces
WORKDIR /app
COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev --no-install-project
COPY factory ./factory
RUN uv sync --no-dev && chown -R factory:factory /app

USER factory
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
CMD ["factory", "run"]
