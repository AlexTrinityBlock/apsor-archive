"""blink-multilingual-64M, run exactly as its model card shows.

The card's usage is::

    from model2vec import StaticModel
    model = StaticModel.from_pretrained("minishlab/blink-multilingual-64M")
    embeddings = model.encode([...])

The only difference is that the model loads from the directory the image
fetched at build time (``HF_HUB_OFFLINE=1``), not from the Hub. Tokenization,
truncation (``max_length`` 8192 from the model's ``config.json``), mean
pooling, and normalization (``normalize: true`` from the same file) all happen
inside model2vec. An empty or whitespace-only text has no tokens, and
model2vec returns a zero vector for it.
"""

import os

from model2vec import StaticModel

MODEL_NAME = "blink-multilingual-64M"
MODEL = StaticModel.from_pretrained(
    os.environ.get("EMBEDDING_MODEL_DIR", "/models/blink-multilingual-64M")
)


def encode(texts: list[str]) -> tuple[list[list[float]], int]:
    vectors = MODEL.encode(texts)
    # Informational usage only: the model's own tokenizer counts the tokens.
    # It plays no part in the vectors.
    tokens = sum(
        len(item.ids)
        for item in MODEL.tokenizer.encode_batch_fast(texts, add_special_tokens=False)
    )
    return vectors.tolist(), tokens
