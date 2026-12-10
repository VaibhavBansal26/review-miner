"""Theme discovery pipeline: embed -> classify -> (UMAP) -> HDBSCAN -> keywords -> name -> quotes."""
from __future__ import annotations

import json
import os
import re
import time

import numpy as np
from sklearn.cluster import HDBSCAN
from sklearn.feature_extraction.text import CountVectorizer

from .classify import classify
from .db import get_conn
from .embed import embed, review_text
from .namer import name_clusters

ASSIGN_MIN_SIM = float(os.environ.get("ASSIGN_MIN_SIM", "0.45"))

EXTRA_STOP = {"product", "item", "box", "just", "really", "like", "did", "does", "got", "get", "one", "would", "also",
              "amazon", "ve", "don", "didn", "doesn", "im", "br", "thing", "things", "bit", "lot", "way"}


def _to_vec_literal(v: np.ndarray) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


# ---------------------------------------------------------------- embed + classify
def embed_missing(progress=lambda *_: None) -> int:
    with get_conn() as conn:
        rows = conn.execute("SELECT id, title, body FROM reviews WHERE embedding IS NULL ORDER BY id").fetchall()
    if not rows:
        return 0
    texts = [review_text(r["title"], r["body"]) for r in rows]
    vecs = embed(texts, progress=lambda done, total: progress("embedding", done, total))
    with get_conn() as conn:
        conn.execute("CREATE TEMP TABLE emb (id bigint, e vector) ON COMMIT DROP")
        with conn.cursor().copy("COPY emb (id, e) FROM STDIN") as cp:
            for r, v in zip(rows, vecs):
                cp.write_row((r["id"], _to_vec_literal(v)))
        conn.execute("UPDATE reviews r SET embedding = emb.e FROM emb WHERE r.id = emb.id")
    return len(rows)


def _vec(v) -> np.ndarray:
    return np.asarray(v.to_numpy() if hasattr(v, "to_numpy") else v, dtype=np.float32)


def load_matrix(where: str = "TRUE"):
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT id, title, body, rating, embedding FROM reviews WHERE embedding IS NOT NULL AND {where} ORDER BY id"
        ).fetchall()
    ids = np.array([r["id"] for r in rows], dtype=np.int64)
    X = np.vstack([_vec(r["embedding"]) for r in rows]) if rows else np.zeros((0, 1))
    return rows, ids, X


def classify_all(progress=lambda *_: None) -> int:
    rows, ids, X = load_matrix()
    if not rows:
        return 0
    progress("classifying", 0, len(rows))
    texts = [review_text(r["title"], r["body"]) for r in rows]
    labels = classify(X, texts, [r["rating"] for r in rows])
    with get_conn() as conn:
        conn.execute("CREATE TEMP TABLE cls (id bigint, s text, sc real, t text) ON COMMIT DROP")
        with conn.cursor().copy("COPY cls (id, s, sc, t) FROM STDIN") as cp:
            for i, (s, sc, t) in zip(ids, labels):
                cp.write_row((int(i), s, sc, t))
        conn.execute("UPDATE reviews r SET sentiment = cls.s, sentiment_score = cls.sc, review_type = cls.t FROM cls WHERE r.id = cls.id")
    progress("classifying", len(rows), len(rows))
    return len(rows)


# ---------------------------------------------------------------- clustering helpers
def _reduce(X: np.ndarray, n_components: int, seed: int = 42) -> np.ndarray:
    try:
        import umap

        return umap.UMAP(n_components=n_components, n_neighbors=15, min_dist=0.0, metric="cosine",
                         random_state=seed, low_memory=True).fit_transform(X)
    except ImportError:
        from sklearn.decomposition import PCA

        return PCA(n_components=min(n_components * 4, X.shape[1]), random_state=seed).fit_transform(X)


def _keywords(docs_by_cluster: dict[int, list[str]], top_n: int = 12) -> dict[int, list[str]]:
    """Class-based TF-IDF: words frequent in one cluster and rare across the others."""
    labels = sorted(docs_by_cluster)
    joined = [" ".join(docs_by_cluster[l]) for l in labels]
    from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS

    vec = CountVectorizer(ngram_range=(1, 2), stop_words=list(ENGLISH_STOP_WORDS | EXTRA_STOP), min_df=2,
                          token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z]+\b", max_features=60000)
    counts = vec.fit_transform(joined).astype(np.float64)
    tf = counts.multiply(1 / np.asarray(counts.sum(axis=1)).clip(min=1))
    avg_words = counts.sum() / len(labels)
    idf = np.log(1 + avg_words / np.asarray(counts.sum(axis=0)).ravel().clip(min=1))
    scores = tf.multiply(idf).tocsr()
    vocab = np.array(vec.get_feature_names_out())
    out = {}
    for row, label in enumerate(labels):
        r = scores.getrow(row).toarray().ravel()
        picked: list[str] = []
        for idx in r.argsort()[::-1]:
            term = vocab[idx]
            if r[idx] <= 0 or len(picked) >= top_n:
                break
            if any(set(term.split()) & set(p.split()) for p in picked):
                continue
            picked.append(term)
        out[label] = picked
    return out


SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")


def _best_quote(text: str, centroid: np.ndarray, max_len: int = 260) -> str:
    """Pick the sentence(s) of a review that best express the theme."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_len:
        return text
    sents = [s for s in SENT_SPLIT.split(text) if len(s) > 15][:12]
    if len(sents) <= 1:
        return text[:max_len].rsplit(" ", 1)[0] + "…"
    sims = embed(sents) @ centroid
    best = int(sims.argmax())
    quote = sents[best]
    if len(quote) < 90 and best + 1 < len(sents):
        quote = f"{quote} {sents[best + 1]}"
    return quote if len(quote) <= max_len else quote[:max_len].rsplit(" ", 1)[0] + "…"


# ---------------------------------------------------------------- assignment via pgvector
def assign_to_themes(conn, min_sim: float = ASSIGN_MIN_SIM, only_unassigned: bool = True) -> int:
    """Attach reviews to their nearest theme centroid using pgvector's cosine distance operator."""
    cur = conn.execute(
        f"""
        UPDATE reviews r SET theme_id = s.tid, theme_sim = s.sim
        FROM (
            SELECT r2.id AS rid, t.id AS tid, 1 - (r2.embedding <=> t.centroid) AS sim
            FROM reviews r2
            CROSS JOIN LATERAL (
                SELECT id, centroid FROM themes
                WHERE kind = coalesce(r2.review_type, kind)   -- stay within the same polarity
                ORDER BY centroid <=> r2.embedding LIMIT 1
            ) t
            WHERE r2.embedding IS NOT NULL {"AND r2.theme_id IS NULL" if only_unassigned else ""}
        ) s
        WHERE r.id = s.rid AND s.sim >= %s
        """,
        (min_sim,),
    )
    return cur.rowcount


def refresh_theme_stats(conn) -> None:
    conn.execute(
        """
        UPDATE themes t SET size = s.n, avg_sentiment = s.sent, avg_rating = s.rating
        FROM (SELECT theme_id, count(*) n, avg(sentiment_score) sent, avg(rating) rating
              FROM reviews WHERE theme_id IS NOT NULL GROUP BY theme_id) s
        WHERE t.id = s.theme_id
        """
    )


# ---------------------------------------------------------------- main entry points
def _cluster_params(n: int, override: int | None) -> tuple[int, str]:
    """Large groups: 'leaf' selection finds fine-grained themes. Small groups: 'eom' avoids over-splitting."""
    if n >= 2000:
        return override or max(10, min(120, n // 90)), "leaf"
    return override or max(10, n // 25), "eom"


def _cluster_group(Xg: np.ndarray, mcs: int, min_samples: int, method: str) -> np.ndarray:
    Z = _reduce(Xg, 5) if len(Xg) > 60 else Xg
    return HDBSCAN(min_cluster_size=mcs, min_samples=min(min_samples, mcs), cluster_selection_method=method).fit_predict(Z)


def discover_themes(progress=lambda *_: None, min_cluster_size: int | None = None, min_samples: int = 5) -> dict:
    """Cluster complaints, praise and requests separately so each theme has one clear polarity."""
    t0 = time.time()
    rows, ids, X = load_matrix()
    n = len(rows)
    if n < 50:
        raise ValueError(f"Need at least 50 embedded reviews to find themes, have {n}.")
    texts = [review_text(r["title"], r["body"]) for r in rows]
    with get_conn() as conn:
        rtype = {r["id"]: r["review_type"] for r in conn.execute("SELECT id, review_type FROM reviews").fetchall()}
    kinds = np.array([rtype.get(int(i)) or "praise" for i in ids])

    labels = np.full(n, -1)
    group_kind: dict[int, str] = {}
    mcs_used = {}
    next_label = 0
    for kind in ("complaint", "praise", "request"):
        gidx = np.where(kinds == kind)[0]
        if len(gidx) < 30:
            continue
        mcs, method = _cluster_params(len(gidx), min_cluster_size)
        mcs_used[kind] = f"{mcs} ({method})"
        progress(f"clustering {kind}s (UMAP + HDBSCAN)", 0, 1)
        g = _cluster_group(X[gidx], mcs, min_samples, method)
        for c in sorted(set(g) - {-1}):
            labels[gidx[g == c]] = next_label
            group_kind[next_label] = kind
            next_label += 1

    progress("2D map (UMAP 2d)", 0, 1)
    M = _reduce(X, 2, seed=7)

    cluster_ids = sorted(group_kind)
    progress("extracting keywords", 0, 1)
    kw: dict[int, list[str]] = {}
    for kind in ("complaint", "praise", "request"):
        cs = [c for c in cluster_ids if group_kind[c] == kind]
        if len(cs) >= 2:
            kw |= _keywords({c: [texts[i] for i in np.where(labels == c)[0]] for c in cs})
        elif cs:
            kw |= _keywords({c: [texts[i] for i in np.where(labels == c)[0]] for c in cs} |
                            {-1: [texts[i] for i in np.where(kinds != kind)[0]]})

    clusters = []
    for c in cluster_ids:
        idx = np.where(labels == c)[0]
        centroid = X[idx].mean(0)
        centroid /= np.linalg.norm(centroid)
        sims = X[idx] @ centroid
        order = idx[np.argsort(-sims)]
        ratings = [rows[i]["rating"] for i in idx if rows[i]["rating"] is not None]
        # samples: 10 most central + 5 spread across the cluster for coverage
        spread = order[len(order) // 4 :: max(1, len(order) // 6)][:5]
        sample_idx = list(dict.fromkeys([*order[:10], *spread]))
        clusters.append({
            "label": int(c), "idx": idx, "centroid": centroid, "order": order, "size": len(idx),
            "kind": group_kind[c], "keywords": kw.get(c, []),
            "mix": f"all {group_kind[c]}s" + (f", average rating {np.mean(ratings):.1f}/5" if ratings else ""),
            "samples": [{"text": texts[i], "rating": rows[i]["rating"]} for i in sample_idx],
        })
    mcs = mcs_used

    progress("naming themes", 0, len(clusters))
    names, namer = name_clusters(clusters)

    with get_conn() as conn:
        run_id = conn.execute(
            "INSERT INTO theme_runs (n_reviews, params) VALUES (%s, %s) RETURNING id",
            (n, json.dumps({"min_cluster_size": mcs, "min_samples": min_samples, "assign_min_sim": ASSIGN_MIN_SIM})),
        ).fetchone()["id"]
        conn.execute("UPDATE reviews SET theme_id = NULL, theme_sim = NULL")
        conn.execute("DELETE FROM themes")
        # 2D map coordinates
        conn.execute("CREATE TEMP TABLE m (id bigint, x real, y real) ON COMMIT DROP")
        with conn.cursor().copy("COPY m (id, x, y) FROM STDIN") as cp:
            for i, (x, y) in zip(ids, M):
                cp.write_row((int(i), float(x), float(y)))
        conn.execute("UPDATE reviews r SET map_x = m.x, map_y = m.y FROM m WHERE r.id = m.id")

        theme_ids = {}
        for cl, nm in zip(clusters, names):
            tid = conn.execute(
                "INSERT INTO themes (run_id, cluster_label, name, description, kind, keywords, size, centroid)"
                " VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                (run_id, cl["label"], nm["name"], nm["description"], cl["kind"],
                 cl["keywords"], cl["size"], cl["centroid"]),
            ).fetchone()["id"]
            theme_ids[cl["label"]] = tid
            cl["theme_id"] = tid

        conn.execute("CREATE TEMP TABLE a (id bigint, tid int, sim real) ON COMMIT DROP")
        with conn.cursor().copy("COPY a (id, tid, sim) FROM STDIN") as cp:
            for cl in clusters:
                sims = X[cl["idx"]] @ cl["centroid"]
                for i, s in zip(cl["idx"], sims):
                    cp.write_row((int(ids[i]), cl["theme_id"], float(s)))
        conn.execute("UPDATE reviews r SET theme_id = a.tid, theme_sim = a.sim FROM a WHERE r.id = a.id")

        # HDBSCAN noise points: soft-assign to the nearest centroid when close enough (pgvector)
        soft = assign_to_themes(conn)
        refresh_theme_stats(conn)

        progress("picking quotes", 0, len(clusters))
        for k, cl in enumerate(clusters):
            for rank, i in enumerate(cl["order"][:8]):
                conn.execute(
                    "INSERT INTO theme_quotes (theme_id, review_id, rank, quote) VALUES (%s,%s,%s,%s)",
                    (cl["theme_id"], int(ids[i]), rank, _best_quote(rows[i]["body"], cl["centroid"])),
                )
            progress("picking quotes", k + 1, len(clusters))

        noise = conn.execute("SELECT count(*) c FROM reviews WHERE theme_id IS NULL").fetchone()["c"]
        conn.execute(
            "UPDATE theme_runs SET finished_at = now(), n_themes = %s, n_noise = %s, namer = %s WHERE id = %s",
            (len(clusters), noise, namer, run_id),
        )
    return {"run_id": run_id, "reviews": n, "themes": len(clusters), "hdbscan_noise": int((labels == -1).sum()), "per_type_min_cluster_size": mcs,
            "soft_assigned": soft, "unassigned": noise, "namer": namer,
            "seconds": round(time.time() - t0, 1)}


def run_full(progress=lambda *_: None, recluster: bool = True, **kw) -> dict:
    embedded = embed_missing(progress)
    classified = classify_all(progress)
    result = {"embedded": embedded, "classified": classified}
    with get_conn() as conn:
        has_themes = conn.execute("SELECT count(*) c FROM themes").fetchone()["c"] > 0
    if recluster or not has_themes:
        result |= discover_themes(progress, **kw)
    else:
        with get_conn() as conn:
            result["assigned_to_existing"] = assign_to_themes(conn)
            refresh_theme_stats(conn)
    return result
