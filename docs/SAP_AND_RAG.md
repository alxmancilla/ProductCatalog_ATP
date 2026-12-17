# SAP as Source of Record + Optional RAG

## 1. Target architecture: from Elasticsearch + Cosmos to one Atlas catalog

```
 TODAY (as described by the customer)                     TARGET (this demo's pattern)
 ┌──────────┐   ┌──────────────┐   ┌───────────────┐      ┌──────────────┐  delta / CDC   ┌──────────────────────────────┐
 │   SAP    │──▶│   Cosmos DB  │──▶│ Elasticsearch │      │ SAP S/4HANA  │──────────────▶│ MongoDB Atlas                 │
 └──────────┘   └──────────────┘   └───────────────┘      │ material,    │  sync worker   │  products (+ embeddings)      │
       │                │                 │               │ pricing,     │  (map → validate│  offers   (account projection)│
       ▼                ▼                 ▼               │ customer     │   → re-embed)   │  Atlas Search + Vector Search │
   B2B, CT Catalog: several system-to-system calls         └──────────────┘                └──────────────┬───────────────┘
   per page (catalog store + search engine + sync)                                          one catalog API │
                                                                                     B2B storefront · CT Catalog (TBC)
```

What changes: product content, lexical search, facets, vector search and account offers are served from **one** Atlas cluster. There is no separate search engine to keep in sync. Atlas Search and Vector Search indexes update automatically from the `products` collection, and a SKU lookup or search is one query to one system.

What does **not** change: SAP remains the system of record. Atlas holds a read-optimized projection. Integrations with B2B and CT Catalog stay in place, but now consume the Atlas catalog API (direction and contract to be confirmed).

## 2. SAP mapping (profile: `sourceOfRecord`)

`profiles/masters-pharma/profile.json → sourceOfRecord` declares:
- `externalId`: the `sapMaterialNumber` field, zero-padded to 18 digits like SAP `MATNR`. It is an exact-lookup identifier: users can type `4100001` or `000000000004100001`.
- `fieldMap`: SAP field → catalog path, with optional `:number` / `:list` (pipe-separated) coercion. Standard fields: `MATNR`, `MAKTX`, `MTART`, `LVORM` (deletion flag → `status: "discontinued"`). Pharmacy attributes use **assumed `ZZ_*` extension fields**. Replace them with the customer's real extract fields (for example from MARA, MAKT, MARC, MVKE, classification characteristics, or a CDS view).
- `plant`, `salesOrg`, `materialType`: stamped into `sources.sap` for provenance.

Each product carries `sources.sap = { system, materialNumber, materialType, plant, salesOrg, syncedAt }`, shown on the detail page.

## 3. Sync pattern (`catalog_demo/sync/source_sync.py`, `PROFILE=masters-pharma uv run scripts/sap_sync.py`)

For each delta record:
1. **Map** the record through the `fieldMap` and normalize `MATNR`.
2. **Merge** it onto the existing document (partial deltas keep untouched attributes), or create a new one.
3. **Validate** with the same profile-generated rules as the Atlas `$jsonSchema`. Invalid records are **rejected and reported**, not loaded.
4. **Re-embed only if the embedding text changed** (`embeddingMeta.sourceHash`). An identical record is a no-op.
5. **Apply** with `bulk_write` (replace/upsert + discontinue). In mock mode the script prints the plan. With stock locations (Masters DCs), each replaced product gets its availability summary re-stamped from live inventory, and a new SKU gets starting inventory (insert-only), so it is orderable straight away.


Sample: `profiles/masters-pharma/sap-delta.sample.json` → 1 update with re-embed, 1 insert, 1 discontinue, 1 rejected (missing dosage form).

**Production delivery options to decide with the customer** (not implemented): SAP IDoc (MATMAS) or OData/CDS extraction → SAP Integration Suite, Kafka or an ETL tool → a sync worker (this logic) → Atlas. Alternatively, land raw records in a staging collection and have a change stream or Atlas Stream Processing apply them. Prices and inventory follow the same pattern into `offers`. Atlas does not connect to SAP by itself.

## 4. Optional RAG step (`catalog_demo/rag.py`, UI tab "Ask (RAG)", `GET /api/ask`)

1. **Guardrails first:** the profile's `contentPolicy` refuses clinical, equivalence and substitution questions before any retrieval or LLM call. An identifier in the question goes to exact lookup.
2. **Retrieve (hybrid):** `$vectorSearch` (semantic) **and** `$search` (lexical, so names like "atorvastatin" and counts like "1000" match exactly) run with the same structured filters.
   - On MongoDB 8.0+ this is **one `$rankFusion` query**.
   - Otherwise it's two parallel results-only queries (no facet or count work) fused with the same RRF formula in app code.
   - The vector branch uses the same exact/ANN planner as the Describe-it tab. Each card shows "retrieved via vector #n + keyword #m".
3. **Ground:** the top-k products are rendered as excerpts containing only **public** fields. Account price and stock are never sent to the model, even for licensed buyers.
4. **Generate:** OpenAI (Responses API by default, `LLM_API=chat` for Chat Completions) or Anthropic (Messages API), set with `LLM_PROVIDER`, `LLM_MODEL` and an API key, at temperature 0 (models that reject `temperature` are retried without it). **Through an AI gateway**, set `LLM_GATEWAY_URL` (e.g. `https://ai-gateway.corp.mongodb.com`; requests go to `<gateway>/openai/v1` or `<gateway>/anthropic/v1`) and `AI_GATEWAY_API_KEY`; switching provider is then only `LLM_PROVIDER` + `LLM_MODEL`. `LLM_BASE_URL` overrides the full URL; both win over shell-wide `ANTHROPIC_*` / `OPENAI_*` variables. For OpenAI reasoning models, `LLM_REASONING_EFFORT=low` keeps grounded answers at about 2.5 s (measured with `gpt-6.1-terra`; 3–19 s at the default effort). The UI badge reads "<Provider> <model> via gateway". The instructions are to answer only from the excerpts, cite SKUs in `[SKU]` form, give no clinical advice, and never mention prices. Without a key, a **SIMULATED** template answer is returned and labeled in the UI and API.
5. **Verify:** every cited SKU is checked against the retrieved set. Unsupported citations are flagged in red. The full prompt is visible under *Under the hood → Last query*. Retrieval and generation timings are shown.

Limitations: answer quality with a real LLM has **not** been evaluated here (no key available). Validate it with a labeled question set, citation precision and refusal tests before showing it to customers. Decide with compliance whether any generated text may appear on a licensed-buyer site.
