"""Name and describe each cluster. Uses Claude when credentials are available, else keyword naming."""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor

NAMER_MODEL = os.environ.get("NAMER_MODEL", "claude-opus-5-5")
USE_LLM = os.environ.get("THEME_NAMER", "auto")  # auto | claude | keywords

SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "2-5 word theme name, specific (e.g. 'Late or missing deliveries')"},
        "description": {"type": "string", "description": "One or two sentences on what these reviewers are saying"},
    },
    "required": ["name", "description"],
    "additionalProperties": False,
}

PROMPT = """You are labelling one cluster of product reviews found by an embedding + HDBSCAN pipeline.
Every review in this cluster was classified as a {kind}. Give the theme a short, specific name a product
manager would recognise (name the shared issue or topic, not the product), and describe what reviewers
are saying in one or two plain sentences. Base everything only on the reviews below.

Distinctive keywords: {keywords}
Review mix: {mix}

Reviews closest to the cluster centre:
{samples}"""


def _client():
    try:
        import anthropic

        client = anthropic.Anthropic()
        return client
    except Exception:
        return None


def _keyword_name(keywords: list[str], kind: str, size: int) -> dict:
    top = [k for k in keywords if " " in k][:2] or keywords[:2]
    name = " / ".join(t.capitalize() for t in top) if top else "Miscellaneous"
    return {
        "name": name,
        "description": f"{kind.capitalize()}s that keep mentioning: {', '.join(keywords[:8])}. "
                       "(Keyword summary: set ANTHROPIC_API_KEY to have Claude name and describe themes.)",
        "kind": kind,
    }


def _claude_name(client, cluster: dict) -> dict:
    samples = "\n".join(f"- ({s['rating'] or '?'}★) {s['text'][:400]}" for s in cluster["samples"])
    response = client.beta.messages.create(
        model=NAMER_MODEL,
        max_tokens=1024,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{
            "role": "user",
            "content": PROMPT.format(kind=cluster["kind"], keywords=", ".join(cluster["keywords"][:12]), mix=cluster["mix"], samples=samples),
        }],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("refused")
    text = next(b.text for b in response.content if b.type == "text")
    data = json.loads(text)
    data["name"] = data["name"].strip()[:80]
    return data


def name_clusters(clusters: list[dict]) -> tuple[list[dict], str]:
    """clusters: [{keywords, samples:[{text,rating}], mix:str, kind:str, size:int}] -> names, namer used."""
    fallback = [_keyword_name(c["keywords"], c["kind"], c["size"]) for c in clusters]
    if USE_LLM == "keywords":
        return fallback, "keywords"
    client = _client()
    if client is None:
        return fallback, "keywords"
    # probe once so a missing credential falls back quickly instead of failing N times
    try:
        first = _claude_name(client, clusters[0]) if clusters else None
    except Exception as exc:  # auth / network / refusal
        if USE_LLM == "claude":
            raise
        print(f"[namer] Claude unavailable ({type(exc).__name__}: {str(exc)[:120]}); using keyword names")
        return fallback, "keywords"

    def work(i):
        try:
            return _claude_name(client, clusters[i])
        except Exception as exc:
            print(f"[namer] cluster {i} fell back to keywords: {exc}")
            return fallback[i]

    with ThreadPoolExecutor(max_workers=8) as pool:
        rest = list(pool.map(work, range(1, len(clusters))))
    return [first, *rest], f"claude:{NAMER_MODEL}"
