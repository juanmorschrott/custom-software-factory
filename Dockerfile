FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# The Agent SDK's bundled CLI refuses some modes as root: run as a normal user.
RUN useradd --create-home --uid 1000 factory
WORKDIR /app
COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev --no-install-project
COPY factory ./factory
RUN uv sync --no-dev && chown -R factory:factory /app

USER factory
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
CMD ["factory", "run"]
