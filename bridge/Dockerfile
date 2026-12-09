# syntax=docker/dockerfile:1
# Multi-stage build of the factorio-mcp bridge. Build context: ./bridge
#   docker build --platform linux/amd64 -t factorio-mcp-bridge:0.1.0 bridge/

# python:3.12-slim
ARG PYTHON_IMAGE=python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
# ghcr.io/astral-sh/uv:0.12.10
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.12.10@sha256:2bb3ebca0a796a155094a27773d290c4b074572e6107f171d88d086682fd2500

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON_PREFERENCE=only-system \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=0
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src ./src
# Exact versions from uv.lock, no dev tools, package installed (not editable) into /app/.venv.
RUN uv sync --frozen --no-dev --no-editable

FROM ${PYTHON_IMAGE} AS runtime
# Same base image as the builder, so the venv's interpreter symlink stays valid.
COPY --from=builder /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
# 845:845 = owner of the Factorio config files (read access to rconpw). No user is created.
# /data is the mount point of the named volume; a new volume inherits this ownership.
RUN mkdir /data && chown 845:845 /data
USER 845:845
WORKDIR /data
ENTRYPOINT ["factorio-mcp"]
CMD ["serve"]
