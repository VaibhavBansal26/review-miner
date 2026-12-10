"""Import reviews from CSV uploads or a public dataset, deduplicated and tagged by product and date."""
from __future__ import annotations

import hashlib
import io
import json
import re
import uuid
from datetime import datetime, timezone

import pandas as pd
import requests

from .db import get_conn

# Column-name candidates for auto-mapping CSV headers (lower-cased, punctuation stripped).
COLUMN_ALIASES = {
    "body": ["body", "text", "review", "reviewtext", "reviewbody", "content", "comment", "comments", "feedback", "message"],
    "title": ["title", "summary", "headline", "reviewtitle", "subject"],
    "product": ["product", "productname", "productid", "product_id", "asin", "parentasin", "sku", "item", "app", "brand"],
    "date": ["date", "reviewdate", "reviewedat", "createdat", "created", "timestamp", "time", "datetime", "submittedat", "unixreviewtime"],
    "rating": ["rating", "stars", "score", "overall", "starrating", "reviewrating"],
    "external_id": ["id", "reviewid", "externalid", "uuid"],
}

HF_BASE = "https://huggingface.co/datasets/McAuley-Lab/Amazon-Reviews-2023/resolve/main/raw"
PUBLIC_DATASETS = {
    # key: (category file stem, human label)
    "amazon_subscription_boxes": ("Subscription_Boxes", "Amazon Reviews 2023 · Subscription Boxes (~16k)"),
    "amazon_magazine_subscriptions": ("Magazine_Subscriptions", "Amazon Reviews 2023 · Magazine Subscriptions (~71k)"),
    "amazon_gift_cards": ("Gift_Cards", "Amazon Reviews 2023 · Gift Cards (~152k)"),
    "amazon_software": ("Software", "Amazon Reviews 2023 · Software (4.9M, streamed)"),
    "amazon_appliances": ("Appliances", "Amazon Reviews 2023 · Appliances (2.1M, streamed)"),
}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def content_hash(body: str, product: str) -> str:
    normalized = re.sub(r"\s+", " ", body.strip().lower())
    return hashlib.sha256(f"{product}|{normalized}".encode()).hexdigest()


def map_columns(columns: list[str], overrides: dict[str, str] | None = None) -> dict[str, str | None]:
    """Return {field: source column} for the canonical fields."""
    overrides = {k: v for k, v in (overrides or {}).items() if v}
    by_norm = {_norm(c): c for c in columns}
    mapping: dict[str, str | None] = {}
    for field, aliases in COLUMN_ALIASES.items():
        if field in overrides:
            mapping[field] = overrides[field]
            continue
        mapping[field] = next((by_norm[_norm(a)] for a in aliases if _norm(a) in by_norm), None)
    return mapping


def _parse_dates(series: pd.Series) -> pd.Series:
    if pd.api.types.is_numeric_dtype(series):
        s = pd.to_numeric(series, errors="coerce")
        unit = "ms" if s.dropna().median() > 1e11 else "s"
        return pd.to_datetime(s, unit=unit, utc=True, errors="coerce")
    return pd.to_datetime(series, utc=True, errors="coerce", format="mixed")


def normalize_frame(df: pd.DataFrame, mapping: dict[str, str | None], default_product: str | None) -> pd.DataFrame:
    if not mapping.get("body"):
        raise ValueError(
            f"Couldn't find a review-text column. Columns seen: {list(df.columns)}. "
            "Name one of them 'text', 'review' or 'body', or pass a column mapping."
        )
    out = pd.DataFrame()
    out["body"] = df[mapping["body"]].astype(str).str.strip()
    out["title"] = df[mapping["title"]].astype(str).str.strip() if mapping.get("title") else None
    if mapping.get("product"):
        out["product"] = df[mapping["product"]].fillna(default_product or "unknown").astype(str).str.strip()
    else:
        out["product"] = default_product or "unknown"
    out["rating"] = pd.to_numeric(df[mapping["rating"]], errors="coerce") if mapping.get("rating") else None
    now = pd.Timestamp(datetime.now(timezone.utc))
    out["reviewed_at"] = _parse_dates(df[mapping["date"]]).fillna(now) if mapping.get("date") else now
    out["external_id"] = df[mapping["external_id"]].astype(str) if mapping.get("external_id") else None
    out = out[out["body"].str.len() >= 3]
    out = out[~out["body"].str.lower().isin({"nan", "none", "null"})]
    if mapping.get("title"):
        out["title"] = out["title"].where(~out["title"].isin(["nan", "None", ""]), None)
    return out


def insert_reviews(df: pd.DataFrame, source: str) -> dict:
    """Dedupe within the batch and against the DB (content hash), then bulk insert via COPY."""
    batch = uuid.uuid4().hex[:12]
    df = df.copy()
    df["content_hash"] = [content_hash(b, p) for b, p in zip(df["body"], df["product"])]
    total = len(df)
    df = df.drop_duplicates("content_hash")
    dup_in_file = total - len(df)

    with get_conn() as conn:
        conn.execute(
            "CREATE TEMP TABLE staging (source text, external_id text, product text, title text, body text,"
            " rating real, reviewed_at timestamptz, content_hash text, import_batch text) ON COMMIT DROP"
        )
        with conn.cursor().copy(
            "COPY staging (source, external_id, product, title, body, rating, reviewed_at, content_hash, import_batch) FROM STDIN"
        ) as cp:
            for r in df.itertuples(index=False):
                rating = None if r.rating is None or pd.isna(r.rating) else float(r.rating)
                cp.write_row((
                    source, None if r.external_id in (None, "nan") else r.external_id, r.product,
                    r.title if isinstance(r.title, str) and r.title else None, r.body, rating,
                    r.reviewed_at.to_pydatetime(), r.content_hash, batch,
                ))
        cur = conn.execute(
            "INSERT INTO reviews (source, external_id, product, title, body, rating, reviewed_at, content_hash, import_batch)"
            " SELECT * FROM staging ON CONFLICT (content_hash) DO NOTHING"
        )
        inserted = cur.rowcount
    return {
        "batch": batch,
        "rows_read": total,
        "duplicates_in_file": dup_in_file,
        "duplicates_in_db": len(df) - inserted,
        "inserted": inserted,
    }


def import_csv(raw: bytes, default_product: str | None = None, overrides: dict | None = None, source: str = "csv") -> dict:
    df = pd.read_csv(io.BytesIO(raw), dtype=str, keep_default_na=False, na_values=[""])
    mapping = map_columns(list(df.columns), overrides)
    # numeric timestamps arrive as str because of dtype=str; convert when the whole column is digits
    if mapping.get("date") and df[mapping["date"]].dropna().str.fullmatch(r"\d{9,13}").all():
        df[mapping["date"]] = pd.to_numeric(df[mapping["date"]], errors="coerce")
    frame = normalize_frame(df, mapping, default_product)
    result = insert_reviews(frame, source)
    result["column_mapping"] = mapping
    return result


def _load_product_titles(stem: str) -> dict[str, str]:
    """Product titles from the dataset's metadata file (only fetched for small categories)."""
    url = f"{HF_BASE}/meta_categories/meta_{stem}.jsonl"
    titles: dict[str, str] = {}
    try:
        head = requests.head(url, allow_redirects=True, timeout=20)
        if int(head.headers.get("content-length", 0)) > 60_000_000:
            return titles
        with requests.get(url, stream=True, timeout=60) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if line:
                    m = json.loads(line)
                    if m.get("parent_asin") and m.get("title"):
                        titles[m["parent_asin"]] = m["title"][:200]
    except requests.RequestException:
        pass
    return titles


def import_public_dataset(key: str, limit: int = 20000, top_products: int | None = None) -> dict:
    """Stream the first `limit` reviews of an Amazon Reviews 2023 category from Hugging Face."""
    if key not in PUBLIC_DATASETS:
        raise ValueError(f"Unknown dataset {key!r}. Options: {list(PUBLIC_DATASETS)}")
    stem, label = PUBLIC_DATASETS[key]
    url = f"{HF_BASE}/review_categories/{stem}.jsonl"
    rows = []
    with requests.get(url, stream=True, timeout=60) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if not line:
                continue
            r = json.loads(line)
            rows.append({
                "body": r.get("text") or "",
                "title": r.get("title") or None,
                "product": r.get("parent_asin") or r.get("asin") or "unknown",
                "rating": r.get("rating"),
                "date": r.get("timestamp"),
                "external_id": f"{r.get('user_id')}:{r.get('asin')}:{r.get('timestamp')}",
            })
            if len(rows) >= limit:
                break
    df = pd.DataFrame(rows)
    # Amazon review text contains HTML line breaks
    df["body"] = df["body"].str.replace(r"<br\s*/?>", " ", regex=True).str.strip()
    if top_products:
        keep = df["product"].value_counts().head(top_products).index
        df = df[df["product"].isin(keep)]
    mapping = {k: k for k in ["body", "title", "product", "rating", "external_id"]} | {"date": "date"}
    frame = normalize_frame(df, mapping, None)
    result = insert_reviews(frame, source=key)

    titles = _load_product_titles(stem)
    if titles:
        products = set(frame["product"])
        with get_conn() as conn:
            conn.cursor().executemany(
                "INSERT INTO products (product, title) VALUES (%s, %s) ON CONFLICT (product) DO UPDATE SET title = EXCLUDED.title",
                [(p, titles[p]) for p in products if p in titles],
            )
    result["dataset"] = label
    return result
