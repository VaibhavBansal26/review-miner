"""Per-review sentiment and type (complaint / praise / request).

Sentiment: a logistic-regression head on the review embeddings, trained on the dataset's own star
ratings when there are enough of them (weak supervision), otherwise zero-shot against anchor
sentences. When a review has a rating, the rating is blended in.
Type: feature-request phrasing wins; otherwise the sign of the sentiment decides complaint vs praise.
"""
from __future__ import annotations

import re

import numpy as np
from sklearn.linear_model import LogisticRegression

from .embed import embed

REQUEST_RE = re.compile(
    r"\b(i wish|wish (it|they|there)|would (be|love) (nice|great|helpful|better)|would love (to see|if|a|an)|"
    r"it would be (nice|great|helpful|better)|please (add|make|include|bring|offer|consider|let)|"
    r"(should|could) (add|include|offer|have an? option|let (us|you))|needs? (an? )?(option|setting|way to|feature)|"
    r"(add|offer|include) (an? )?(option|setting|feature|ability)|feature request|hope (they|you) (add|will|make|offer)|"
    r"(would|'d) like (to see|an option|the option|the ability)|if only (it|they)|missing (an? )?(feature|option)|"
    r"wish list|suggestion:|suggest(ion)? (that|they|you))",
    re.I,
)

POS_ANCHORS = [
    "I love this, it is excellent and works perfectly.",
    "Great value, very happy with my purchase, highly recommend.",
    "Fantastic quality, exceeded my expectations.",
    "Wonderful experience, five stars.",
]
NEG_ANCHORS = [
    "Terrible, it broke immediately and I want a refund.",
    "Very disappointed, poor quality and a waste of money.",
    "Awful customer service, never buying again.",
    "Does not work, arrived damaged, one star.",
]


def classify(embeddings: np.ndarray, texts: list[str], ratings: list[float | None]) -> list[tuple[str, float, str]]:
    r = np.array([np.nan if x is None else float(x) for x in ratings])
    labeled = ~np.isnan(r) & (r != 3)
    y = (r[labeled] >= 4).astype(int)
    if labeled.sum() >= 200 and y.sum() >= 30 and (len(y) - y.sum()) >= 30:
        clf = LogisticRegression(max_iter=2000, C=2.0, class_weight="balanced")
        clf.fit(embeddings[labeled], y)
        model_score = clf.predict_proba(embeddings)[:, 1] * 2 - 1
    else:
        anchors = embed(POS_ANCHORS + NEG_ANCHORS)
        pos = embeddings @ anchors[: len(POS_ANCHORS)].T
        neg = embeddings @ anchors[len(POS_ANCHORS):].T
        model_score = np.tanh((pos.mean(1) - neg.mean(1)) * 8)

    rating_score = (r - 3) / 2  # 1..5 stars -> -1..1
    score = np.where(np.isnan(rating_score), model_score, 0.5 * model_score + 0.5 * rating_score)

    out = []
    for s, text in zip(score, texts):
        sentiment = "positive" if s > 0.25 else "negative" if s < -0.25 else "neutral"
        if REQUEST_RE.search(text):
            rtype = "request"
        else:
            rtype = "complaint" if s < 0 else "praise"
        out.append((sentiment, float(s), rtype))
    return out
