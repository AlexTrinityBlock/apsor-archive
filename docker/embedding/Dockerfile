# syntax=docker/dockerfile:1
# Default local embedding model: blink-multilingual-64M (MIT, 256 dimensions), a
# static token-embedding model. It runs exactly as its model card shows, with
# the official model2vec library (no PyTorch): blink/model.py holds the card's
# two calls and server.py the HTTP layer. Dependencies come from blink/uv.lock
# (hash-pinned, installed with uv); `make audit` checks them with pip-audit.
# The model files are fetched at build time from a pinned revision and
# verified by SHA-256; they are never part of the repository.
# docker-compose.embedding-a8m.yml builds Dockerfile.a8m instead;
# docker-compose.embedding-external.yml turns this service off.
FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS deps

COPY --from=uv /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON=/usr/local/bin/python \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /src
COPY blink/pyproject.toml blink/uv.lock ./
RUN uv sync --locked --no-dev

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ARG MODEL_REPO=minishlab/blink-multilingual-64M
ARG MODEL_REVISION=be0565fc0d7792f1c12ebcb8f6a3dcf399b95a86

# The app runs from the uv-built venv; the base image's pip is not shipped.
RUN python -m pip uninstall --yes --quiet pip \
    && useradd --system --uid 10002 --home-dir /nonexistent embedding
COPY --from=deps /opt/venv /opt/venv

# The three files StaticModel.from_pretrained reads from a local directory.
ADD --chmod=555 --checksum=sha256:38526cfc629dd36c9eec41977ff6dcbf54f6f6da65bae8921c0acdaa4f7af6de \
    https://huggingface.co/${MODEL_REPO}/resolve/${MODEL_REVISION}/config.json \
    /models/blink-multilingual-64M/config.json
ADD --chmod=555 --checksum=sha256:e5709f744dde2ccdff6799e608308765cb55f7ca9287f33f38bfe2d4a965b3d0 \
    https://huggingface.co/${MODEL_REPO}/resolve/${MODEL_REVISION}/model.safetensors \
    /models/blink-multilingual-64M/model.safetensors
ADD --chmod=555 --checksum=sha256:ef35c27d219591f17dede1e0c14f4c5b9ccf5240faad4b1bb24bcbf51470b97d \
    https://huggingface.co/${MODEL_REPO}/resolve/${MODEL_REVISION}/tokenizer.json \
    /models/blink-multilingual-64M/tokenizer.json
COPY --chmod=555 server.py /app/server.py
COPY --chmod=555 blink/model.py /app/model.py

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    EMBEDDING_MODEL_DIR=/models/blink-multilingual-64M

USER embedding
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health').read()"]
CMD ["python", "/app/server.py"]
