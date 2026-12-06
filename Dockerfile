# syntax=docker/dockerfile:1

# The runtime base ships a system Python so the virtualenv symlink remains
# readable by the non-root application user. The previous uv-image-only runtime
# pointed the venv at /root/.local, which uid 10001 cannot traverse.
FROM ghcr.io/astral-sh/uv:bookworm-slim AS uv

# The frontend is compiled inside the image, so the repository does not carry a
# generated bundle and a source change cannot ship a stale client.
FROM oven/bun:1.3.6-alpine AS web

WORKDIR /app/frontend

COPY frontend/package.json frontend/bun.lock ./
COPY frontend/patches ./patches
RUN bun install --frozen-lockfile

COPY frontend/ ./
RUN bun run build

FROM python:3.13-slim AS runtime

COPY --from=uv /usr/local/bin/uv /usr/local/bin/uv
COPY --from=uv /usr/local/bin/uvx /usr/local/bin/uvx

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_FROZEN=1 \
    UV_PYTHON=/usr/local/bin/python \
    UV_PYTHON_DOWNLOADS=never \
    APSOR_DATA_DIR=/data \
    APSOR_STATIC_DIR=/app/frontend/dist \
    PYTHONUNBUFFERED=1

WORKDIR /app/backend

# fonts-wqy-microhei (about 5 MB, Apache-2.0 or GPLv3 with the font exception)
# gives the thumbnail renderer one face with Latin, digits, punctuation, and CJK
# glyphs for text, Markdown, and spreadsheet snapshots. Pillow does not fall
# back between fonts, so a CJK-only face would draw Latin text as boxes.
RUN apt-get update \
    && apt-get install --no-install-recommends -y ca-certificates fonts-wqy-microhei \
    && rm -rf /var/lib/apt/lists/*

# DeepSeek's published tokenizer, read by the official `tokenizers` library to
# count a deepseek-* request before compaction (app/infrastructure/ai/
# token_counting.py). It is the tokenizer.json of DeepSeek-V4.1-Flash-1017,
# the model the API's `deepseek-flash` name serves; DeepSeek-V4-Pro-0813 has
# the same vocabulary and merges. Fetched from a pinned revision, verified by
# SHA-256, never committed, and never fetched at runtime. --chmod also applies
# to the created folders, so 555 keeps them traversable for the app user.
ARG DEEPSEEK_TOKENIZER_REPO=deepseek-ai/DeepSeek-V4.1-Flash-1017
ARG DEEPSEEK_TOKENIZER_REVISION=08c8657f02291e11b6f6b63e0e16014f8e748518
ADD --chmod=555 --checksum=sha256:c90dfa01249db1be4245780a052ede752e1361c612ac6d08e2bdada7d599476b \
    https://huggingface.co/${DEEPSEEK_TOKENIZER_REPO}/resolve/${DEEPSEEK_TOKENIZER_REVISION}/tokenizer.json \
    /opt/apsor/tokenizers/deepseek-v4/tokenizer.json

COPY backend/pyproject.toml backend/uv.lock backend/README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY backend/ ./
RUN uv sync --frozen --no-dev
# The project is an editable install, so UV_COMPILE_BYTECODE covers only the
# dependencies. /app is root-owned and the app user cannot cache .pyc files at
# runtime, so the project's own code is compiled here.
RUN python -m compileall -q /app/backend/app

COPY --from=web /app/frontend/dist /app/frontend/dist
COPY LICENSE THIRD_PARTY_NOTICES.md /app/

# /app stays root-owned and read-only to the app user: nothing writes there at
# runtime (all bytecode is compiled at build, archive bytes and the first-run
# password file live under /data, temporary files under /tmp). Only /data is
# handed to the app user, so no layer duplicates the whole tree.
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data \
    && chown app:app /data
USER app

# Put the project venv on PATH so host commands such as
# `docker compose exec api apsor-archive reset-root-password` resolve.
ENV PATH="/app/backend/.venv/bin:${PATH}"

VOLUME ["/data"]
EXPOSE 8000
CMD ["/app/backend/.venv/bin/apsor-archive", "--host", "0.0.0.0", "--port", "8000"]
