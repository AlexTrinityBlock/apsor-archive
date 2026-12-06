"""Local OpenAI-compatible embedding server.

Serves ``POST /v1/embeddings`` and ``GET /health`` on the Compose network only.
Two CPU backends, chosen by ``EMBEDDING_BACKEND``:

* ``static`` (default): blink-multilingual-64M, a static token-embedding model.
  A text's vector is the mean of its token vectors (unknown tokens skipped),
  then L2 normalization, the same as model2vec. The weights are held as
  float16 (about 125 MiB); encoding is a table lookup, so it is very fast.
* ``openvino``: bekko-embedding-v1-a8m, a small transformer run with OpenVINO:
  mean pooling over the last hidden state, then L2 normalization, the same as
  the model's sentence-transformers configuration.

Queries and documents need no prefix in either model.

Requests are never logged; only startup and error classes are printed.
"""

import json
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
from tokenizers import Tokenizer

BACKEND = os.environ.get("EMBEDDING_BACKEND", "static")
MODEL_DIR = os.environ.get("EMBEDDING_MODEL_DIR", "/models/blink-multilingual-64M")
MODEL_NAME = os.environ.get("EMBEDDING_MODEL_NAME", "blink-multilingual-64M")
MAX_TOKENS = int(os.environ.get("EMBEDDING_MAX_TOKENS", "512"))
BATCH_SIZE = int(os.environ.get("EMBEDDING_BATCH_SIZE", "4"))
THREADS = os.environ.get("EMBEDDING_THREADS", "")
MAX_INPUTS = 256
MAX_BODY_BYTES = 8 * 1024 * 1024


def load_static_weights(path: str) -> np.ndarray:
    """Read the single float32 matrix of a safetensors file as float16.

    The file is memory-mapped and converted once, so the float32 copy is never
    fully resident; no safetensors or torch dependency is needed.
    """
    with open(path, "rb") as handle:
        header_size = int.from_bytes(handle.read(8), "little")
        header = json.loads(handle.read(header_size))
    tensor = next(value for key, value in header.items() if key != "__metadata__")
    if tensor["dtype"] != "F32" or len(tensor["shape"]) != 2:
        raise ValueError("expected one 2-D float32 tensor")
    start, end = tensor["data_offsets"]
    rows, columns = tensor["shape"]
    if (end - start) != rows * columns * 4:
        raise ValueError("tensor size does not match its shape")
    offset = 8 + header_size + start
    mapped = np.memmap(path, dtype="<f4", mode="r", offset=offset, shape=(rows, columns))
    weights = np.array(mapped, dtype=np.float16)
    del mapped
    return weights


TOKENIZER = Tokenizer.from_file(os.path.join(MODEL_DIR, "tokenizer.json"))
TOKENIZER.no_padding()

if BACKEND == "static":
    WEIGHTS = load_static_weights(os.path.join(MODEL_DIR, "model.safetensors"))
    TOKENIZER.no_truncation()
    UNKNOWN_ID = TOKENIZER.token_to_id("[UNK]")

    def embed(texts: list[str]) -> tuple[list[list[float]], int]:
        encodings = TOKENIZER.encode_batch(texts, add_special_tokens=False)
        tokens = 0
        vectors = np.zeros((len(texts), WEIGHTS.shape[1]), dtype=np.float32)
        for row, encoding in enumerate(encodings):
            ids = [token for token in encoding.ids if token != UNKNOWN_ID][:MAX_TOKENS]
            tokens += len(ids)
            if ids:
                vectors[row] = WEIGHTS[ids].astype(np.float32).mean(axis=0)
        vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
        return [vector.astype(float).tolist() for vector in vectors], tokens

elif BACKEND == "openvino":
    import openvino as ov

    def load_model():
        core = ov.Core()
        config = {"PERFORMANCE_HINT": "LATENCY"}
        if THREADS:
            config["INFERENCE_NUM_THREADS"] = int(THREADS)
        model = core.read_model(os.path.join(MODEL_DIR, "openvino", "openvino_model.xml"))
        return core.compile_model(model, "CPU", config)

    COMPILED = load_model()
    INPUT_NAMES = {port.get_any_name() for port in COMPILED.inputs}
    TOKENIZER.enable_truncation(max_length=MAX_TOKENS)
    # One inference at a time bounds memory; OpenVINO already uses every core.
    INFER_LOCK = threading.Lock()

    def embed(texts: list[str]) -> tuple[list[list[float]], int]:
        encodings = TOKENIZER.encode_batch(texts)
        tokens = sum(len(item.ids) for item in encodings)
        order = sorted(range(len(texts)), key=lambda i: len(encodings[i].ids))
        vectors: list[np.ndarray | None] = [None] * len(texts)
        for start in range(0, len(order), BATCH_SIZE):
            batch = order[start : start + BATCH_SIZE]
            width = max(len(encodings[i].ids) for i in batch)
            ids = np.zeros((len(batch), width), dtype=np.int64)
            mask = np.zeros((len(batch), width), dtype=np.int64)
            for row, i in enumerate(batch):
                seq = encodings[i].ids
                ids[row, : len(seq)] = seq
                mask[row, : len(seq)] = 1
            inputs = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in INPUT_NAMES:
                inputs["token_type_ids"] = np.zeros_like(ids)
            with INFER_LOCK:
                hidden = COMPILED(inputs)[0]
            weights = mask[..., None].astype(np.float32)
            pooled = (hidden * weights).sum(axis=1) / np.maximum(weights.sum(axis=1), 1e-9)
            pooled /= np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)
            for row, i in enumerate(batch):
                vectors[i] = pooled[row]
        return [vector.astype(float).tolist() for vector in vectors], tokens

else:
    raise SystemExit(f"unknown EMBEDDING_BACKEND {BACKEND!r}")


class Handler(BaseHTTPRequestHandler):
    server_version = "apsor-embedding"

    def log_message(self, format, *args):
        return  # never log request lines

    def _send(self, status: HTTPStatus, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: HTTPStatus, message: str) -> None:
        self._send(status, {"error": {"message": message, "type": "invalid_request_error"}})

    def do_GET(self):
        if self.path == "/health":
            self._send(HTTPStatus.OK, {"status": "ok", "model": MODEL_NAME})
        else:
            self._error(HTTPStatus.NOT_FOUND, "Not found.")

    def do_POST(self):
        if self.path.rstrip("/") not in {"/v1/embeddings", "/embeddings"}:
            self._error(HTTPStatus.NOT_FOUND, "Not found.")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length <= 0 or length > MAX_BODY_BYTES:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Body is empty or too large.")
            return
        try:
            payload = json.loads(self.rfile.read(length))
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "Body is not JSON.")
            return
        texts = payload.get("input") if isinstance(payload, dict) else None
        if isinstance(texts, str):
            texts = [texts]
        if (
            not isinstance(texts, list)
            or not texts
            or len(texts) > MAX_INPUTS
            or not all(isinstance(text, str) for text in texts)
        ):
            self._error(HTTPStatus.BAD_REQUEST, f"input must be 1 to {MAX_INPUTS} strings.")
            return
        try:
            vectors, tokens = embed(texts)
        except Exception as exc:  # report the class only, never the text
            print(f"embedding failed: {type(exc).__name__}", flush=True)
            self._send(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": {"message": "Embedding failed.", "type": "server_error"}},
            )
            return
        self._send(
            HTTPStatus.OK,
            {
                "object": "list",
                "model": MODEL_NAME,
                "data": [
                    {"object": "embedding", "index": index, "embedding": vector}
                    for index, vector in enumerate(vectors)
                ],
                "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
            },
        )


def main() -> None:
    port = int(os.environ.get("EMBEDDING_PORT", "8000"))
    embed(["warm up"])
    print(f"{MODEL_NAME} ready on port {port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
