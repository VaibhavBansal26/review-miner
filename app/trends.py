"""Weekly volume per theme (date-bucketed in Postgres) and spike detection."""
from __future__ import annotations

import os

import numpy as np
import pandas as pd
from scipy.stats import poisson

from .db import get_conn

BASELINE_WEEKS = int(os.environ.get("SPIKE_BASELINE_WEEKS", "8"))
SPIKE_P = float(os.environ.get("SPIKE_P", "0.001"))
SPIKE_MIN_COUNT = int(os.environ.get("SPIKE_MIN_COUNT", "5"))
SPIKE_MIN_RATIO = float(os.environ.get("SPIKE_MIN_RATIO", "2.0"))


def weekly_counts(product: str | None = None, theme_ids: list[int] | None = None) -> pd.DataFrame:
    """Return a dense week x theme matrix of review counts plus a `_total` column."""
    where, params = ["TRUE"], []
    if product:
        where.append("product = %s")
        params.append(product)
    sql = f"""
        SELECT date_trunc('week', reviewed_at)::date AS week, theme_id, count(*) AS n
        FROM reviews WHERE {' AND '.join(where)}
        GROUP BY 1, 2 ORDER BY 1
    """
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["theme_id"] = df["theme_id"].fillna(-1).astype(int)
    mat = df.pivot_table(index="week", columns="theme_id", values="n", aggfunc="sum", fill_value=0)
    full = pd.date_range(mat.index.min(), mat.index.max(), freq="W-MON").date
    mat = mat.reindex(full, fill_value=0)
    mat["_total"] = mat.sum(axis=1)
    if theme_ids is not None:
        keep = [t for t in theme_ids if t in mat.columns]
        mat = mat[keep + ["_total"]]
    return mat


def detect_spikes(mat: pd.DataFrame) -> pd.DataFrame:
    """Flag weeks where a theme's count jumps well above its trailing baseline.

    A spike needs: count >= SPIKE_MIN_COUNT, count >= SPIKE_MIN_RATIO x the trailing BASELINE_WEEKS
    mean, a Poisson tail probability P(X >= count | baseline) below SPIKE_P (so a jump from 2 to 5
    in a small theme is not an alert, while 0 -> 8 is), and the theme's *share* of all reviews that
    week must be up too (so a site-wide traffic surge doesn't flag every theme).
    """
    if mat.empty:
        return pd.DataFrame(columns=["theme_id", "week", "count", "baseline", "z", "ratio"])
    total = mat["_total"].astype(float)
    out = []
    for tid in [c for c in mat.columns if c not in ("_total", -1)]:
        s = mat[tid].astype(float)
        base_mean = s.shift(1).rolling(BASELINE_WEEKS, min_periods=4).mean()
        base_std = s.shift(1).rolling(BASELINE_WEEKS, min_periods=4).std().fillna(0)
        share = s / total.replace(0, np.nan)
        base_share = share.shift(1).rolling(BASELINE_WEEKS, min_periods=4).mean()
        z = (s - base_mean) / np.maximum(base_std, 1.0)
        ratio = s / np.maximum(base_mean, 0.5)
        # inflate lambda for volatile series so noisy themes need a bigger jump
        lam = np.maximum(base_mean + 0.5 * base_std, 0.5)
        pval = pd.Series(poisson.sf(s.values - 1, lam.fillna(np.inf).values), index=s.index)
        mask = (s >= SPIKE_MIN_COUNT) & (ratio >= SPIKE_MIN_RATIO) & (pval < SPIKE_P) & (share >= 1.5 * base_share)
        for wk in s.index[mask.fillna(False).values]:
            out.append({"theme_id": int(tid), "week": wk, "count": int(s[wk]), "baseline": round(float(base_mean[wk]), 2),
                        "z": round(float(z[wk]), 1), "ratio": round(float(ratio[wk]), 1),
                        "p": float(f"{pval[wk]:.2g}")})
    return pd.DataFrame(out)


def alerts(product: str | None = None, recent_weeks: int = 12) -> dict:
    """Spikes in the last `recent_weeks` weeks of data (relative to the newest review) plus all history."""
    mat = weekly_counts(product)
    spikes = detect_spikes(mat)
    if spikes.empty:
        return {"as_of": str(mat.index.max()) if not mat.empty else None, "active": [], "history": []}
    as_of = mat.index.max()
    cutoff = pd.Timestamp(as_of) - pd.Timedelta(weeks=recent_weeks)
    with get_conn() as conn:
        names = {r["id"]: r for r in conn.execute("SELECT id, name, kind FROM themes").fetchall()}
    spikes = spikes[spikes["theme_id"].isin(names)]
    spikes["name"] = spikes["theme_id"].map(lambda t: names[t]["name"])
    spikes["kind"] = spikes["theme_id"].map(lambda t: names[t]["kind"])
    spikes["week"] = spikes["week"].astype(str)
    spikes = spikes.sort_values(["week", "z"], ascending=[False, False])
    active = spikes[pd.to_datetime(spikes["week"]) >= cutoff]
    return {"as_of": str(as_of), "active": active.to_dict("records"), "history": spikes.to_dict("records")}
