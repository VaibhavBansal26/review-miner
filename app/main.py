"""FastAPI app: import, pipeline jobs, theme dashboard API, and the static frontend."""
from __future__ import annotations

import json
import threading
import time
import traceback
from pathlib import Path

import pandas as pd
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import ingest, pipeline, trends
from .db import get_conn, init_schema

app = FastAPI(title="Review Miner")
STATIC = Path(__file__).parent / "static"


@app.on_event("startup")
def _startup():
    init_schema()


# ------------------------------------------------------------------ background jobs
JOB: dict = {"id": 0, "state": "idle"}
_job_lock = threading.Lock()


def _start_job(kind: str, fn, *args, **kwargs) -> dict:
    with _job_lock:
        if JOB.get("state") == "running":
            raise HTTPException(409, f"A {JOB['kind']} job is already running")
        JOB.clear()
        JOB.update(id=int(time.time() * 1000), kind=kind, state="running", stage="starting", done=0, total=0,
                   started=time.time(), result=None, error=None, log=[])

    def progress(stage, done, total):
        JOB.update(stage=stage, done=done, total=total)

    def run():
        try:
            JOB["result"] = fn(progress, *args, **kwargs)
            JOB["state"] = "done"
        except Exception as exc:  # surface the error to the UI
            traceback.print_exc()
            JOB.update(state="error", error=f"{type(exc).__name__}: {exc}")
        JOB["finished"] = time.time()

    threading.Thread(target=run, daemon=True).start()
    return dict(JOB)


def _import_then_process(progress, importer, recluster: bool):
    progress("importing", 0, 1)
    imported = importer()
    progress("importing", 1, 1)
    processed = pipeline.run_full(progress, recluster=recluster) if imported["inserted"] else {}
    return {"import": imported, "pipeline": processed}


@app.get("/api/jobs/current")
def current_job():
    j = dict(JOB)
    if j.get("started"):
        j["elapsed"] = round((j.get("finished") or time.time()) - j["started"], 1)
    return j


@app.get("/api/datasets")
def datasets():
    return [{"key": k, "label": v[1]} for k, v in ingest.PUBLIC_DATASETS.items()]


class DatasetImport(BaseModel):
    key: str = "amazon_subscription_boxes"
    limit: int = 20000
    top_products: int | None = None
    recluster: bool = True


@app.post("/api/import/dataset")
def import_dataset(req: DatasetImport):
    if req.key not in ingest.PUBLIC_DATASETS:
        raise HTTPException(400, f"Unknown dataset {req.key}")
    return _start_job("import", _import_then_process,
                      lambda: ingest.import_public_dataset(req.key, req.limit, req.top_products), req.recluster)


@app.post("/api/import/csv")
async def import_csv(
    file: UploadFile = File(...),
    product: str | None = Form(None),
    mapping: str | None = Form(None),
    recluster: bool = Form(False),
):
    raw = await file.read()
    overrides = json.loads(mapping) if mapping else None
    # validate columns synchronously so a bad file gets an immediate 400
    try:
        cols = list(pd.read_csv(__import__("io").BytesIO(raw), nrows=5, dtype=str).columns)
    except Exception as exc:
        raise HTTPException(400, f"Couldn't read CSV: {exc}")
    m = ingest.map_columns(cols, overrides)
    if not m.get("body"):
        raise HTTPException(400, f"No review-text column found in {cols}. Name it 'text', 'review' or 'body'.")
    source = f"csv:{file.filename}"
    return _start_job("import", _import_then_process,
                      lambda: ingest.import_csv(raw, product or None, overrides, source), recluster)


class PipelineRun(BaseModel):
    recluster: bool = True
    min_cluster_size: int | None = None


@app.post("/api/pipeline/run")
def run_pipeline(req: PipelineRun):
    kw = {"min_cluster_size": req.min_cluster_size} if req.min_cluster_size else {}
    return _start_job("pipeline", pipeline.run_full, recluster=req.recluster, **kw)


# ------------------------------------------------------------------ read API
def _product_clause(product: str | None, alias: str = "r") -> tuple[str, list]:
    return (f" AND {alias}.product = %s", [product]) if product else ("", [])


@app.get("/api/overview")
def overview(product: str | None = None):
    pc, pp = _product_clause(product)
    with get_conn() as conn:
        stats = conn.execute(
            f"""SELECT count(*) n, min(reviewed_at) first, max(reviewed_at) last,
                       count(*) FILTER (WHERE embedding IS NULL) unembedded,
                       count(*) FILTER (WHERE theme_id IS NULL AND embedding IS NOT NULL) unthemed,
                       count(DISTINCT product) products, avg(rating) avg_rating
                FROM reviews r WHERE TRUE {pc}""", pp).fetchone()
        mix = conn.execute(
            f"SELECT review_type, sentiment, count(*) n FROM reviews r WHERE review_type IS NOT NULL {pc} GROUP BY 1, 2", pp
        ).fetchall()
        run = conn.execute("SELECT * FROM theme_runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
        n_themes = conn.execute("SELECT count(*) c FROM themes").fetchone()["c"]
    return {"stats": stats, "mix": mix, "last_run": run, "themes": n_themes}


@app.get("/api/products")
def products():
    with get_conn() as conn:
        return conn.execute(
            """SELECT r.product, p.title, count(*) n FROM reviews r LEFT JOIN products p USING (product)
               GROUP BY 1, 2 ORDER BY n DESC LIMIT 300"""
        ).fetchall()


@app.get("/api/themes")
def themes(product: str | None = None, kind: str | None = None, spark_weeks: int = 52):
    pc, pp = _product_clause(product)
    kc, kp = (" AND t.kind = %s", [kind]) if kind else ("", [])
    with get_conn() as conn:
        rows = conn.execute(
            f"""SELECT t.id, t.name, t.description, t.kind, t.keywords, t.size AS total_size,
                       count(r.id) AS size, avg(r.sentiment_score) AS avg_sentiment, avg(r.rating) AS avg_rating,
                       max(r.reviewed_at) AS last_seen
                FROM themes t JOIN reviews r ON r.theme_id = t.id {pc}
                WHERE TRUE {kc}
                GROUP BY t.id ORDER BY count(r.id) DESC""", pp + kp).fetchall()
    mat = trends.weekly_counts(product)
    spikes = trends.detect_spikes(mat)
    tail = mat.tail(spark_weeks) if not mat.empty else mat
    as_of = pd.Timestamp(mat.index.max()) if not mat.empty else None
    for r in rows:
        tid = r["id"]
        r["spark"] = [int(x) for x in tail[tid].tolist()] if tid in tail.columns else []
        s = spikes[spikes["theme_id"] == tid] if not spikes.empty else spikes
        r["spikes"] = len(s)
        if len(s):
            last = pd.Timestamp(s["week"].max())
            r["last_spike"] = str(last.date())
            r["spike_active"] = bool(as_of is not None and (as_of - last).days <= 84)
        # recent momentum: last 12 weeks vs the 12 before
        if tid in mat.columns and len(mat) >= 24:
            recent, prior = mat[tid].iloc[-12:].sum(), mat[tid].iloc[-24:-12].sum()
            r["momentum"] = round((recent - prior) / max(prior, 1), 2)
    return {"as_of": str(as_of.date()) if as_of is not None else None, "themes": rows}


@app.get("/api/themes/{theme_id}")
def theme_detail(theme_id: int, product: str | None = None):
    pc, pp = _product_clause(product)
    with get_conn() as conn:
        t = conn.execute(
            "SELECT id, name, description, kind, keywords, size, avg_sentiment, avg_rating FROM themes WHERE id = %s",
            (theme_id,)).fetchone()
        if not t:
            raise HTTPException(404, "theme not found")
        quotes = conn.execute(
            f"""SELECT q.quote, q.rank, r.id AS review_id, r.rating, r.reviewed_at, r.product, p.title AS product_title,
                       r.sentiment, r.title
                FROM theme_quotes q JOIN reviews r ON r.id = q.review_id LEFT JOIN products p ON p.product = r.product
                WHERE q.theme_id = %s {pc} ORDER BY q.rank""", [theme_id] + pp).fetchall()
        sentiment = conn.execute(
            f"SELECT sentiment, count(*) n FROM reviews r WHERE theme_id = %s {pc} GROUP BY 1", [theme_id] + pp).fetchall()
        top_products = conn.execute(
            f"""SELECT r.product, p.title, count(*) n FROM reviews r LEFT JOIN products p USING (product)
                WHERE theme_id = %s {pc} GROUP BY 1, 2 ORDER BY n DESC LIMIT 6""", [theme_id] + pp).fetchall()
        # nearest neighbouring themes by centroid distance (pgvector)
        related = conn.execute(
            """SELECT o.id, o.name, o.kind, round((1 - (o.centroid <=> t.centroid))::numeric, 3) AS similarity
               FROM themes t, themes o WHERE t.id = %s AND o.id <> t.id
               ORDER BY o.centroid <=> t.centroid LIMIT 5""", (theme_id,)).fetchall()
    mat = trends.weekly_counts(product)
    spikes = trends.detect_spikes(mat)
    s = spikes[spikes["theme_id"] == theme_id] if not spikes.empty else spikes
    series = mat[theme_id] if theme_id in mat.columns else pd.Series(dtype=int)
    t.update(quotes=quotes, sentiment=sentiment, top_products=top_products, related=related,
             trend={"weeks": [str(w) for w in series.index], "counts": [int(x) for x in series.tolist()],
                    "total": [int(x) for x in mat["_total"].tolist()] if not mat.empty else []},
             spikes=[{**r, "week": str(r["week"])} for r in s.to_dict("records")])
    return t


def _review_query(theme_id: int | None, q: str | None, product: str | None, sentiment: str | None,
                  kind: str | None, sort: str, limit: int, offset: int, week: str | None = None):
    where, params = ["TRUE"], []
    if week:
        where.append("r.reviewed_at >= %s::date AND r.reviewed_at < %s::date + 7")
        params += [week, week]
    if theme_id is not None:
        where.append("r.theme_id = %s")
        params.append(theme_id)
    if product:
        where.append("r.product = %s")
        params.append(product)
    if sentiment:
        where.append("r.sentiment = %s")
        params.append(sentiment)
    if kind:
        where.append("r.review_type = %s")
        params.append(kind)
    head_params: list = []
    if q:
        where.append("r.tsv @@ websearch_to_tsquery('english', %s)")
        params.append(q)
        snippet = ("ts_headline('english', r.body, websearch_to_tsquery('english', %s),"
                   " 'StartSel=<mark>,StopSel=</mark>,MaxFragments=2,MaxWords=40,MinWords=15') AS snippet,"
                   " ts_rank(r.tsv, websearch_to_tsquery('english', %s)) AS rank")
        head_params = [q, q]
    else:
        snippet = "NULL AS snippet, NULL::real AS rank"
    order = {
        "recent": "r.reviewed_at DESC",
        "central": "r.theme_sim DESC NULLS LAST",
        "negative": "r.sentiment_score ASC",
        "relevance": "rank DESC NULLS LAST, r.reviewed_at DESC" if q else "r.theme_sim DESC NULLS LAST",
    }.get(sort, "r.reviewed_at DESC")
    w = " AND ".join(where)
    with get_conn() as conn:
        total = conn.execute(f"SELECT count(*) c FROM reviews r WHERE {w}", params).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT r.id, r.title, r.body, r.rating, r.reviewed_at, r.product, p.title AS product_title,
                       r.sentiment, r.sentiment_score, r.review_type, r.theme_id, t.name AS theme_name,
                       r.theme_sim, {snippet}
                FROM reviews r LEFT JOIN themes t ON t.id = r.theme_id LEFT JOIN products p ON p.product = r.product
                WHERE {w} ORDER BY {order} LIMIT %s OFFSET %s""",
            head_params + params + [limit, offset]).fetchall()
    return {"total": total, "reviews": rows}


@app.get("/api/themes/{theme_id}/reviews")
def theme_reviews(theme_id: int, q: str | None = None, product: str | None = None, sentiment: str | None = None,
                  sort: str = "central", week: str | None = None, limit: int = Query(25, le=200), offset: int = 0):
    return _review_query(theme_id, q, product, sentiment, None, sort, limit, offset, week)


@app.get("/api/reviews/{review_id}")
def review(review_id: int):
    with get_conn() as conn:
        r = conn.execute(
            """SELECT r.id, r.title, r.body, r.rating, r.reviewed_at, r.product, p.title AS product_title,
                      r.sentiment, r.sentiment_score, r.review_type, r.theme_id, t.name AS theme_name, r.theme_sim,
                      NULL AS snippet
               FROM reviews r LEFT JOIN themes t ON t.id = r.theme_id LEFT JOIN products p ON p.product = r.product
               WHERE r.id = %s""", (review_id,)).fetchone()
    if not r:
        raise HTTPException(404, "review not found")
    return r


@app.get("/api/search")
def search(q: str, product: str | None = None, kind: str | None = None, sentiment: str | None = None,
           sort: str = "relevance", limit: int = Query(25, le=200), offset: int = 0):
    res = _review_query(None, q, product, sentiment, kind, sort, limit, offset)
    # theme breakdown of the matches
    pc, pp = _product_clause(product)
    with get_conn() as conn:
        res["by_theme"] = conn.execute(
            f"""SELECT t.id, t.name, t.kind, count(*) n FROM reviews r JOIN themes t ON t.id = r.theme_id
                WHERE r.tsv @@ websearch_to_tsquery('english', %s) {pc}
                GROUP BY 1, 2, 3 ORDER BY n DESC LIMIT 8""", [q] + pp).fetchall()
    return res


@app.get("/api/trends")
def trend_series(product: str | None = None, theme_ids: str | None = None):
    ids = [int(x) for x in theme_ids.split(",") if x] if theme_ids else None
    mat = trends.weekly_counts(product, ids)
    if mat.empty:
        return {"weeks": [], "series": {}, "total": []}
    spikes = trends.detect_spikes(trends.weekly_counts(product))
    series = {str(c): [int(x) for x in mat[c].tolist()] for c in mat.columns if c not in ("_total", -1)}
    sp = {}
    if not spikes.empty:
        for r in spikes.to_dict("records"):
            if ids is None or r["theme_id"] in ids:
                sp.setdefault(str(r["theme_id"]), []).append(str(r["week"]))
    return {"weeks": [str(w) for w in mat.index], "series": series,
            "total": [int(x) for x in mat["_total"].tolist()], "spikes": sp}


@app.get("/api/alerts")
def get_alerts(product: str | None = None, recent_weeks: int = 12):
    return trends.alerts(product, recent_weeks)


@app.get("/api/map")
def theme_map(product: str | None = None, limit: int = 8000):
    pc, pp = _product_clause(product)
    with get_conn() as conn:
        pts = conn.execute(
            f"""SELECT r.id, r.map_x x, r.map_y y, r.theme_id, r.review_type kind, left(r.body, 140) AS text
                FROM reviews r WHERE r.map_x IS NOT NULL {pc} ORDER BY random() LIMIT %s""", pp + [limit]).fetchall()
    return pts


# ------------------------------------------------------------------ frontend
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
