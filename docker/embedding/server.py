"""Local OpenAI-compatible embedding server: the HTTP layer only.

Serves ``POST /v1/embeddings`` and ``GET /health`` on the Compose network only.
All model code lives in ``model.py``, which each image copies next to this file
from its model directory (``blink/model.py`` for the default image). That
module runs its model exactly as the official model card shows and exposes:

* ``MODEL_NAME``: the model name reported by ``/health`` and in responses.
* ``encode(texts: list[str]) -> tuple[list[list[float]], int]``: one vector
  per text, in input order, and an informational token count for ``usage``.

Importing ``model`` loads the model; a warm-up call runs before the port opens.
Requests are never logged; only startup and error classes are printed.
"""

import json
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import model

MODEL_NAME = model.MODEL_NAME
MAX_INPUTS = 256
MAX_BODY_BYTES = 8 * 1024 * 1024

# One request encodes at a time: the libraries already use every core, and a
# single in-flight batch bounds memory.
ENCODE_LOCK = threading.Lock()


def embed(texts: list[str]) -> tuple[list[list[float]], int]:
    with ENCODE_LOCK:
        return model.encode(texts)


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
