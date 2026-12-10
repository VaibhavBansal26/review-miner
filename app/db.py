"""Postgres access and schema. Vectors live beside the reviews via pgvector."""
from __future__ import annotations

import os
from contextlib import contextmanager

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://miner:miner@localhost:5455/reviews"
)
EMBED_DIM = int(os.environ.get("EMBED_DIM", "384"))

SCHEMA = f"""
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS theme_runs (
    id           SERIAL PRIMARY KEY,
    started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at  TIMESTAMPTZ,
    n_reviews    INT,
    n_themes     INT,
    n_noise      INT,
    namer        TEXT,
    params       JSONB
);

CREATE TABLE IF NOT EXISTS themes (
    id             SERIAL PRIMARY KEY,
    run_id         INT REFERENCES theme_runs(id) ON DELETE CASCADE,
    cluster_label  INT NOT NULL,
    name           TEXT NOT NULL,
    description    TEXT,
    kind           TEXT,            -- complaint | praise | request (dominant)
    keywords       TEXT[],
    size           INT NOT NULL DEFAULT 0,
    avg_sentiment  REAL,
    avg_rating     REAL,
    centroid       vector({EMBED_DIM}),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS reviews (
    id               BIGSERIAL PRIMARY KEY,
    source           TEXT NOT NULL,
    external_id      TEXT,
    product          TEXT NOT NULL DEFAULT 'unknown',
    title            TEXT,
    body             TEXT NOT NULL,
    rating           REAL,
    reviewed_at      TIMESTAMPTZ NOT NULL,
    content_hash     TEXT NOT NULL UNIQUE,
    import_batch     TEXT,
    imported_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    embedding        vector({EMBED_DIM}),
    sentiment        TEXT,            -- positive | neutral | negative
    sentiment_score  REAL,            -- -1 .. 1
    review_type      TEXT,            -- complaint | praise | request
    theme_id         INT REFERENCES themes(id) ON DELETE SET NULL,
    theme_sim        REAL,
    map_x            REAL,
    map_y            REAL,
    tsv tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('english', coalesce(title, '')), 'A') ||
        setweight(to_tsvector('english', body), 'B')
    ) STORED
);

CREATE INDEX IF NOT EXISTS reviews_tsv_idx      ON reviews USING gin (tsv);
CREATE INDEX IF NOT EXISTS reviews_date_idx     ON reviews (reviewed_at);
CREATE INDEX IF NOT EXISTS reviews_product_idx  ON reviews (product);
CREATE INDEX IF NOT EXISTS reviews_theme_idx    ON reviews (theme_id);
CREATE INDEX IF NOT EXISTS reviews_embed_idx    ON reviews USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS theme_quotes (
    theme_id   INT REFERENCES themes(id) ON DELETE CASCADE,
    review_id  BIGINT REFERENCES reviews(id) ON DELETE CASCADE,
    rank       INT NOT NULL,
    quote      TEXT NOT NULL,
    PRIMARY KEY (theme_id, review_id)
);

CREATE TABLE IF NOT EXISTS products (
    product  TEXT PRIMARY KEY,
    title    TEXT
);
"""


def connect() -> psycopg.Connection:
    conn = psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=False)
    register_vector(conn)
    return conn


@contextmanager
def get_conn():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema() -> None:
    conn = psycopg.connect(DATABASE_URL, autocommit=True)
    try:
        conn.execute(SCHEMA)
    finally:
        conn.close()
