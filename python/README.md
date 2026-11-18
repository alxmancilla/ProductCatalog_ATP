# Catalog discovery demo — Python implementation (default)

This is the default implementation of the demo. Setup, Atlas mode, architecture and results are in the [main README](../README.md).
The Node.js version in the repository root has the same features and API. Both share `profiles/`, `public/` (the browser UI, unchanged), `atlas/` and `.env`.

| Node.js | Python |
|---|---|
| `mongodb` driver | `pymongo` (native async `AsyncMongoClient`) |
| `node:http` | FastAPI + uvicorn |
| `fetch` (Voyage / OpenAI / Anthropic) | `httpx` |
| `node --test` | `pytest` + `pytest-asyncio` |

## Run

Requires Python ≥ 3.11 and [uv](https://docs.astral.sh/uv/).

```bash
cd python
uv sync
uv run python -m catalog_demo.server      # http://localhost:3000  (API docs: /api/docs)
uv run pytest                             # 93 tests, mock mode
```

The server reads `../.env`. Set `DATA_MODE=mock` for an in-memory demo with no cluster. Set `DATA_MODE=atlas` to run real Atlas Search, Vector Search and `$rankFusion` queries.

## Scripts

| Node.js | Python |
|---|---|
| `npm run seed` | `uv run scripts/seed.py [--count N] [--dry-run]` |
| `npm run indexes` (`--status`, `--rollback`, `--prune`) | `uv run scripts/create_indexes.py` (same flags) |
| `npm run print-indexes` | `uv run scripts/print_indexes.py [--out DIR]` |
| `npm run eval:semantic` | `uv run scripts/eval_semantic.py` |
| `npm run sap:sync` | `uv run scripts/sap_sync.py [--file F] [--dry-run]` |
| `npm run atlas:smoke` | `uv run scripts/atlas_smoke.py` |

## Compatibility with the Node.js version

The port was checked to give the same output as the Node.js version:

- **Data generation** uses the same random-number generator, number formatting and rounding. The same profile and seed produce the same SKUs, prices, offers and reorder lists.
- **Simulated local embeddings** are bit-for-bit identical, so mock-mode rankings match.
- **API responses** in mock mode match field for field, including rankings, facets and debug pipelines. The only differences are timing fields.
- **Index definitions and versioned index names** are identical. Both versions can use the same seeded database, Atlas indexes and `catalog_meta.activeIndexes` pointer. You can seed with one version and serve with the other.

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
