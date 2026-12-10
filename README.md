# Review Miner

Load thousands of product reviews and get the themes inside them: recurring complaints, praise and
feature requests, each with a weekly trend line, spike alerts, and real quotes as evidence.

![Review Miner dashboard: summary cards, theme list with sparklines, and a theme's weekly trend and quotes](docs/dashboard.png)

*About 16,000 Amazon subscription-box reviews, grouped into 60 themes.*

## Run it

```bash
uv venv -p 3.12 .venv && uv pip install -p .venv/bin/python -r requirements.txt
./run.sh            # starts Postgres+pgvector (docker, port 5455) and the app on http://localhost:8780
```

Then click **Import**: upload a CSV, or load a public dataset (Amazon Reviews 2023 from Hugging Face).
Theme naming uses Claude when credentials are present (`ANTHROPIC_API_KEY`); otherwise themes get
keyword names from class-based TF-IDF.

## How it works

| Step | Where | What happens |
|---|---|---|
| Import | `app/ingest.py` | CSV columns are auto-mapped (`text/review/body`, `date`, `product`, `rating`, `title`, `id`). Each row is tagged with product and date, hashed on normalised text + product, and bulk-loaded with `COPY … ON CONFLICT DO NOTHING`, so duplicates in the file and against the DB are skipped. |
| Embeddings | `app/embed.py` | Local `sentence-transformers/all-MiniLM-L6-v2` (384-d, runs on MPS/CUDA/CPU), or any OpenAI-compatible `/v1/embeddings` endpoint (`EMBED_PROVIDER=hosted`). Stored in a pgvector column with an HNSW index. |
| Classification | `app/classify.py` | Sentiment: a logistic-regression head on the embeddings, trained on the dataset's own star ratings (zero-shot anchor sentences when there are no ratings), blended with the rating. Type: request phrasing → *request*, else the sentiment sign → *complaint*/*praise*. |
| Theme discovery | `app/pipeline.py` | Complaints, praise and requests are clustered separately, so every theme has one polarity: UMAP → 5-d, then scikit-learn `HDBSCAN` (`leaf` selection for large groups, `eom` for small). Noise points join the nearest centroid of the same type through a pgvector `<=>` query if similarity ≥ 0.45. New reviews imported later are attached the same way, with no re-clustering needed. |
| Naming | `app/namer.py` | Claude (`claude-opus-5-5`, structured JSON output, low effort) gets the c-TF-IDF keywords and the most central reviews and returns a name and description. If no credentials are found, it falls back to keyword names. |
| Evidence | `pipeline.py` | The 8 reviews nearest each centroid; for long reviews, the sentence closest to the centroid becomes the quote. |
| Trends & alerts | `app/trends.py` | `date_trunc('week')` counts per theme in Postgres. A week is a spike when count ≥ 5, ≥ 2× the trailing 8-week mean, Poisson P(X ≥ count) < 0.001, and the theme's share of all reviews also rose. |
| Search | `app/main.py` | A generated, weighted `tsvector` column with a GIN index; `websearch_to_tsquery` (quotes, `-exclude`, `or`) with `ts_headline` snippets. |

## Dashboard

* **Theme list**: filter by product and type. Each theme shows a 52-week sparkline, spike badge and 12-week momentum. Sort by volume, rising, spikes or most negative.
* **Theme panel**: description and keywords; a weekly trend (counts or share of all reviews, 4-week smoothing, compare up to 3 themes) with spike markers; representative quotes; nearby themes by centroid similarity; and every matching review with in-theme search, sentiment filter and paging. Click a week on the chart to read that week's reviews.
* **Alerts strip**: spikes in the 12 weeks up to the newest review, plus all past spikes. Click one to jump to that theme and week.
* **Theme map**: a 2-D UMAP of every review, coloured by type. Hover a dot to read the review; click to open its theme.
* **Search**: full-text search across all reviews, broken down by theme.

## API (selection)

`POST /api/import/csv` (multipart: `file`, `product`, `recluster`) · `POST /api/import/dataset` ·
`POST /api/pipeline/run` · `GET /api/jobs/current` · `GET /api/themes` · `GET /api/themes/{id}` ·
`GET /api/themes/{id}/reviews?q=&week=&sentiment=&sort=` · `GET /api/trends` · `GET /api/alerts` ·
`GET /api/search?q=` · `GET /api/map`

## Settings (env vars)

`DATABASE_URL`, `EMBED_PROVIDER` (`local`|`hosted`), `EMBED_MODEL`, `EMBED_DIM` (set before the
first run if the model isn't 384-d), `EMBED_API_URL`/`EMBED_API_KEY`/`EMBED_API_MODEL`,
`THEME_NAMER` (`auto`|`claude`|`keywords`), `NAMER_MODEL`, `ASSIGN_MIN_SIM`, `SPIKE_P`,
`SPIKE_MIN_COUNT`, `SPIKE_MIN_RATIO`, `SPIKE_BASELINE_WEEKS`.

`samples/synthetic_notes_app_reviews.csv` is **synthetic** test data (a made-up notes app with an
injected crash spike in the last 3 weeks and 25 duplicate rows). Use it to try the CSV import, dedup
and alert path.
