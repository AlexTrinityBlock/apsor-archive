# Optional local embedding model: bekko-embedding-v1-a8m (MIT) on the CPU with
# OpenVINO. Built only when the local-embedding override is enabled. The model
# files are fetched at build time from a pinned revision and verified by SHA-256;
# they are never part of the repository.
FROM python:3.13-slim

ARG MODEL_REPO=hotchpotch/bekko-embedding-v1-a8m
ARG MODEL_REVISION=c721113d59a1d91b447450324f51c4b3332c924a

RUN pip install --no-cache-dir \
        openvino==2026.5.0 \
        tokenizers==0.23.3 \
        numpy==2.5.5 \
    && cd /usr/local/lib/python3.13/site-packages/openvino/libs \
    && rm -f libopenvino_intel_gpu_plugin.so libopenvino_intel_npu_plugin.so \
    && find . -name 'libopenvino_*_frontend.so.*' ! -name 'libopenvino_ir_frontend.so.*' -delete \
    && useradd --system --uid 10002 --home-dir /nonexistent embedding

ADD --chmod=555 --checksum=sha256:087070db9d3f9fbf00b61bd672aac28f046b316db5b073a4c25086ad1ce7d9e6 \
    https://huggingface.co/${MODEL_REPO}/resolve/${MODEL_REVISION}/openvino/openvino_model.xml \
    /models/bekko-embedding-v1-a8m/openvino/openvino_model.xml
ADD --chmod=555 --checksum=sha256:03330e53ab0dd085ff7e24e0dceb9669177f06414657b76276c130eb9e40d53a \
    https://huggingface.co/${MODEL_REPO}/resolve/${MODEL_REVISION}/openvino/openvino_model.bin \
    /models/bekko-embedding-v1-a8m/openvino/openvino_model.bin
ADD --chmod=555 --checksum=sha256:8bd47075711f75a143d1b78e01a41cc65c1c591b00d3cfeffc23db07adce1392 \
    https://huggingface.co/${MODEL_REPO}/resolve/${MODEL_REVISION}/tokenizer.json \
    /models/bekko-embedding-v1-a8m/tokenizer.json
COPY --chmod=555 server.py /app/server.py

USER embedding
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health').read()"]
CMD ["python", "/app/server.py"]
