# syntax=docker/dockerfile:1

FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Dependencies first, in a layer of their own, so a source change reuses it.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-dev

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
# The release names the version it builds, and the package carries it, so every span reads it as
# service.version. A build that names none, such as a pull request's, keeps the tree's version.
ARG SLATE_VERSION=""
# Non-editable, so the package lands in the venv and the runtime stage needs no source tree.
# Frozen, because the stamp edits pyproject.toml after the layer above checked the lock against it.
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -n "$SLATE_VERSION" ]; then uv version --frozen "$SLATE_VERSION"; fi && \
    uv sync --frozen --no-dev --no-editable


FROM python:3.14-slim-bookworm

LABEL org.opencontainers.image.source="https://github.com/datapointchris/slate" \
      org.opencontainers.image.description="slate's API: a work tracker built for coding agents" \
      org.opencontainers.image.licenses="MIT"

# The base tag is rebuilt less often than Debian ships security fixes, so every package it carries
# moves to the current security release here. The API runs from /app/.venv, which uv builds, so the
# base Python's own pip goes: nothing here runs it, and it carries a vendored setuptools of its own.
RUN apt-get update && apt-get upgrade -y && \
    rm -rf /var/lib/apt/lists/* && apt-get clean && \
    python -m pip uninstall --yes pip

# A uid of its own, so files it writes to a mounted volume read as slate's and never as a person's.
RUN groupadd --system --gid 10400 slate && \
    useradd --system --uid 10400 --gid slate --no-create-home --shell /usr/sbin/nologin slate

WORKDIR /app
# Owned by root, so the process cannot rewrite its own code, and the root filesystem can mount read-only.
COPY --from=builder /app/.venv /app/.venv
COPY alembic.ini ./

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Left to its defaults, glibc keeps what each request thread frees, and RSS climbs to the limit.
# Two arenas, and every buffer of 128 KiB or more mapped on its own, keep it level: docs/api-memory.md.
ENV MALLOC_ARENA_MAX=2 \
    MALLOC_MMAP_THRESHOLD_=131072

USER 10400:10400
EXPOSE 8000

# Migrations run as their own step before a rollout: `python -m slate.database.migrate` in this image.
CMD ["uvicorn", "--factory", "slate.api.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--timeout-graceful-shutdown", "10"]
