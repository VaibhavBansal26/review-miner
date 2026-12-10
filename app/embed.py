"""Embeddings: a local sentence-transformers model (default, free) or a hosted OpenAI-compatible endpoint."""
from __future__ import annotations

import os
from functools import lru_cache

import numpy as np
import requests

PROVIDER = os.environ.get("EMBED_PROVIDER", "local")  # local | hosted
LOCAL_MODEL = os.environ.get("EMBED_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
HOSTED_URL = os.environ.get("EMBED_API_URL", "")  # e.g. https://host/v1/embeddings
HOSTED_KEY = os.environ.get("EMBED_API_KEY", "")
HOSTED_MODEL = os.environ.get("EMBED_API_MODEL", "")


@lru_cache(maxsize=1)
def _local_model():
    import torch
    from sentence_transformers import SentenceTransformer

    device = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
    return SentenceTransformer(LOCAL_MODEL, device=device)


def _hosted(texts: list[str], batch: int = 128) -> np.ndarray:
    if not HOSTED_URL:
        raise RuntimeError("EMBED_PROVIDER=hosted needs EMBED_API_URL (and usually EMBED_API_KEY / EMBED_API_MODEL)")
    out = []
    for i in range(0, len(texts), batch):
        resp = requests.post(
            HOSTED_URL,
            headers={"Authorization": f"Bearer {HOSTED_KEY}"} if HOSTED_KEY else {},
            json={"input": texts[i : i + batch], "model": HOSTED_MODEL},
            timeout=120,
        )
        resp.raise_for_status()
        out.extend(d["embedding"] for d in sorted(resp.json()["data"], key=lambda d: d["index"]))
    arr = np.asarray(out, dtype=np.float32)
    return arr / np.linalg.norm(arr, axis=1, keepdims=True).clip(min=1e-9)


def embed(texts: list[str], progress=None) -> np.ndarray:
    """Return L2-normalised embeddings (cosine similarity == dot product)."""
    if not texts:
        return np.zeros((0, int(os.environ.get("EMBED_DIM", "384"))), dtype=np.float32)
    if PROVIDER == "hosted":
        return _hosted(texts)
    model = _local_model()
    chunks, step = [], 1024
    for i in range(0, len(texts), step):
        chunks.append(model.encode(texts[i : i + step], batch_size=64, normalize_embeddings=True, show_progress_bar=False))
        if progress:
            progress(min(i + step, len(texts)), len(texts))
    return np.vstack(chunks).astype(np.float32)


def review_text(title: str | None, body: str) -> str:
    return f"{title}. {body}" if title and title.lower() not in body.lower()[:len(title) + 5] else body
