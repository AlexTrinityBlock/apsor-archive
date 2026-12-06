"""bekko-embedding-v1-a8m, run exactly as its model card's OpenVINO CPU example.

Model card (revision pinned in Dockerfile.a8m):
https://huggingface.co/hotchpotch/bekko-embedding-v1-a8m, section
"Optimized Inference" > "OpenVINO CPU":

    model = SentenceTransformer(
        "hotchpotch/bekko-embedding-v1-a8m",
        backend="openvino",
        device="cpu",
        model_kwargs={"file_name": "openvino/openvino_model.xml", "device": "CPU"},
    )
    model.encode(query, normalize_embeddings=True)

Tokenization, truncation (the model's own max_seq_length, 8192), mean pooling
(1_Pooling/config.json), and normalization are all done by sentence-transformers;
nothing is reimplemented here. The card says queries and documents need no
prefix ("no prefixes or task instructions needed"), and the model's
config_sentence_transformers.json prompts are empty, so none is passed.

The shared HTTP layer (server.py) uses only MODEL_NAME and encode().
"""

import os

from sentence_transformers import SentenceTransformer

MODEL_NAME = "bekko-embedding-v1-a8m"

# The pinned repository snapshot baked into the image; HF_HUB_OFFLINE=1 is set,
# so nothing is fetched at runtime.
MODEL_DIR = os.environ.get("EMBEDDING_MODEL_DIR", "/models/bekko-embedding-v1-a8m")

_MODEL = SentenceTransformer(
    # Card: the hub id. sentence-transformers documents model_name_or_path as
    # "a filepath on disc" or a hub id; this is the same repository, locally.
    MODEL_DIR,
    # Card, OpenVINO CPU section ("recommended for CPU").
    backend="openvino",
    # Card, OpenVINO CPU section.
    device="cpu",
    # Card, OpenVINO CPU section: the default IR and the OpenVINO CPU device.
    model_kwargs={"file_name": "openvino/openvino_model.xml", "device": "CPU"},
)


def encode(texts: list[str]) -> tuple[list[list[float]], int]:
    """Return one unit vector per text and the number of model tokens used.

    server.py calls this one request at a time (its ENCODE_LOCK); the OpenVINO
    model object runs one inference request at a time.
    """
    vectors = _MODEL.encode(
        texts,
        # Card: "Pass normalize_embeddings=True when you plan to search with
        # cosine similarity or dot product."
        normalize_embeddings=True,
        # SentenceTransformer.encode's documented batch_size (default 32).
        # A batch is padded to its longest text, and the model's window is
        # 8192 tokens, so a batch of long chunks can need many GiB (four
        # 8192-token texts did not fit in 5 GiB). One text at a time bounds
        # memory to one full window (about 2.5 GiB peak). Vectors match the
        # default to within 2e-7; short texts encode about 3x slower than at 32.
        batch_size=1,
    )
    # Informational usage only. SentenceTransformer.preprocess is the
    # tokenizer call encode() itself makes (same truncation and special
    # tokens); its attention mask counts the real, non-padding tokens.
    tokens = int(_MODEL.preprocess(texts)["attention_mask"].sum())
    return vectors.tolist(), tokens
