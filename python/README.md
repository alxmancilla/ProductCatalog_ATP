# Catalog discovery demo — Python implementation

Setup, Atlas mode, architecture and results are in the [main README](../README.md). The app uses the shared `profiles/`, `public/` (the browser UI), `atlas/` and `.env` in the repository root.

Stack: `pymongo` (native async `AsyncMongoClient`), FastAPI + uvicorn, `httpx` (Voyage / OpenAI / Anthropic), `pytest` + `pytest-asyncio`.

## Run

Requires Python ≥ 3.11 and [uv](https://docs.astral.sh/uv/).

```bash
cd python
uv sync
uv run python -m catalog_demo.server      # http://localhost:3000  (API docs: /api/docs)
uv run pytest                             # 97 tests, mock mode
```

The server reads `../.env`. Set `DATA_MODE=mock` for an in-memory demo with no cluster. Set `DATA_MODE=atlas` to run real Atlas Search, Vector Search and `$rankFusion` queries.

## Scripts

| Command | Purpose |
|---|---|
| `uv run scripts/seed.py [--count N] [--dry-run]` | Generate and load the catalog |
| `uv run scripts/create_indexes.py [--status \| --rollback \| --prune]` | Blue/green Atlas Search + Vector Search indexes |
| `uv run scripts/print_indexes.py [--out DIR]` | Write index/validator definitions to `atlas/` |
| `uv run scripts/eval_semantic.py` | Semantic search quality (hit@1, P@5) |
| `uv run scripts/sap_sync.py [--file F] [--dry-run]` | Apply an SAP delta |
| `uv run scripts/atlas_smoke.py` | End-to-end checks against Atlas |

## Layout

```
catalog_demo/
  jsutil.py          JS-compatible helpers (String(), toFixed, Math.round, JSON.stringify, localeCompare)
  env.py profile.py schema.py text.py embed.py generate.py vectors.py fusion.py access.py evaluate.py
  pipelines.py       Atlas Search / Vector Search index definitions + aggregation pipelines
  engines/mock.py    in-memory simulation (labeled SIMULATED)
  engines/atlas.py   real Atlas queries; two least-privilege clients; blue/green index pointer
  catalog.py         search routing, ANN/ENN planning, hybrid retrieval, persona shaping
  experience.py      single search box, family pages, reorder list, filter suggestions
  rag.py             grounded answers with verified citations
  sync/source_sync.py  SAP delta planning
  server.py          FastAPI app
scripts/  tests/
```
