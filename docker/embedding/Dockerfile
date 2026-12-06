# Default local embedding model: blink-multilingual-64M (MIT, 256 dimensions), a
# static token-embedding model served on the CPU by numpy. The model files are
# fetched at build time from a pinned revision and verified by SHA-256; they are
# never part of the repository. docker-compose.embedding-a8m.yml builds
# Dockerfile.a8m instead; docker-compose.embedding-external.yml turns this
# service off.
FROM python:3.13-slim

ARG MODEL_REPO=minishlab/blink-multilingual-64M
ARG MODEL_REVISION=be0565fc0d7792f1c12ebcb8f6a3dcf399b95a86

RUN pip install --no-cache-dir \
        tokenizers==0.23.3 \
        numpy==2.5.5 \
    && useradd --system --uid 10002 --home-dir /nonexistent embedding

ADD --chmod=555 --checksum=sha256:e5709f744dde2ccdff6799e608308765cb55f7ca9287f33f38bfe2d4a965b3d0 \
    https://huggingface.co/${MODEL_REPO}/resolve/${MODEL_REVISION}/model.safetensors \
    /models/blink-multilingual-64M/model.safetensors
ADD --chmod=555 --checksum=sha256:ef35c27d219591f17dede1e0c14f4c5b9ccf5240faad4b1bb24bcbf51470b97d \
    https://huggingface.co/${MODEL_REPO}/resolve/${MODEL_REVISION}/tokenizer.json \
    /models/blink-multilingual-64M/tokenizer.json
COPY --chmod=555 server.py /app/server.py

ENV EMBEDDING_BACKEND=static \
    EMBEDDING_MODEL_DIR=/models/blink-multilingual-64M \
    EMBEDDING_MODEL_NAME=blink-multilingual-64M \
    EMBEDDING_MAX_TOKENS=8192

USER embedding
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health').read()"]
CMD ["python", "/app/server.py"]
