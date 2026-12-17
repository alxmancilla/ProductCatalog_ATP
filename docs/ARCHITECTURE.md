# Architecture

These diagrams render on GitHub (Mermaid). Module paths are relative to `catalog_demo/`.

## 1. Solution overview

```mermaid
flowchart LR
    subgraph SRC["Systems of record (simulated)"]
        SAP["SAP S/4HANA<br/>material master · pricing · customers"]
        PIM["PIM / catalog content"]
    end

    subgraph LOAD["Load & sync"]
        SEED["scripts/seed.py<br/>generator + $jsonSchema"]
        SYNC["scripts/sap_sync.py<br/>map → merge → validate → bulk_write"]
        IDX["scripts/create_indexes.py<br/>blue/green index versions"]
    end

    subgraph ATLAS["MongoDB Atlas (one cluster)"]
        PROD[("products<br/>public content + embeddingText")]
        OFF[("offers<br/>accountId + sku · restricted")]
        INV[("inventory · reservations<br/>ATP + holds (TTL)")]
        CART[("carts · orders<br/>bounded cart · checkout")]
        LISTS[("account_lists<br/>reorder history")]
        SYN[("synonyms")]
        META[("catalog_meta<br/>activeIndexes pointer")]
        FTS{{"Atlas Search<br/>catalog_search"}}
        VEC{{"Atlas Vector Search<br/>catalog_vector · Automated Embedding"}}
    end

    subgraph APP["Demo app (Python · FastAPI)"]
        ID["identity.py + access.py<br/>persona → role → allowed fields"]
        EXP["experience.py<br/>Smart search router"]
        SVC["catalog.py<br/>search · hybrid · family"]
        RAG["rag.py<br/>grounded answers"]
        CRT["cart.py + atp.py<br/>hold on add · sell on checkout"]
    end

    subgraph EXT["External AI services"]
        RR["Voyage AI reranker<br/>rerank-3"]
        LLM["LLM via AI gateway<br/>Claude or OpenAI · template answer if not configured"]
    end

    UI["Browser UI<br/>public/ · persona switch · Presenter mode · Explain"]
    PROF["profiles/&lt;retailer&gt;/profile.json<br/>categories · facets · roles · synonyms"]

    SAP --> SYNC
    PIM --> SEED
    SEED --> PROD & OFF & LISTS & SYN
    SYNC --> PROD
    IDX --> FTS & VEC & META
    PROD -. auto-indexed .-> FTS
    PROD -. auto-embedded .-> VEC
    SYN -.-> FTS

    UI -- "/api/*" --> ID --> EXP
    EXP --> SVC
    EXP --> RAG --> SVC
    SVC --> FTS & VEC
    SVC -- "entitled roles only" --> OFF
    SVC --> LISTS
    ID --> CRT
    CRT -- "add / checkout (transactions)" --> INV & CART
    SVC -.-> RR
    RAG -.-> LLM
    PROF -.-> SEED & IDX & APP & UI
```

## 2. Smart search routing (`/api/find`)

```mermaid
flowchart TD
    Q["Query"] --> A{"SKU / SAP material<br/>number pattern?"}
    A -- yes --> X["Exact lookup<br/>indexed find on _id"]
    A -- no --> B{"Question?<br/>ends with ? or starts<br/>with what/how/does…"}
    B -- yes --> R["Answer mode<br/>hybrid retrieval + grounded answer with SKU citations"]
    B -- no --> C{"4+ content words?"}
    C -- yes --> H["Hybrid<br/>$rankFusion: $search + $vectorSearch<br/>+ recognised-attribute pipeline"]
    C -- no --> K["Keyword<br/>$search + facets + count"]
    K --> Z{"0 results?"}
    Z -- yes --> F["Fallback<br/>hybrid, 'closest by meaning' note<br/>+ remove-filter chips"]
    Z -- no --> OUT["Product families + facets<br/>+ 'Narrow down' chips"]

    I["Intent detection (rules, no LLM)<br/>query words + synonyms ↔ facet values"] -.-> R & H & OUT
```

## 3. Request path and access control

```mermaid
sequenceDiagram
    participant U as Browser
    participant S as FastAPI
    participant A as access.py
    participant M as Atlas
    U->>S: GET /api/find?q=… (persona header or OIDC token)
    S->>A: resolve persona → role → entitlement
    S->>S: route query + detect intents (facet vocabulary, cached 5 min)
    S->>M: $rankFusion / $search / $vectorSearch (public fields only)
    alt role entitled to account data
        S->>M: offers for accountId + SKUs
    end
    S-->>U: items (+ price/stock if entitled), facets, suggestions, strategy
```

Notes:
- Hybrid search uses one `$rankFusion` round trip on MongoDB 8.0+; otherwise `$search` and `$vectorSearch` run separately and are fused with RRF in `fusion.py`.
- With Automated Embedding, Atlas embeds both documents and query text; with `EMBEDDING_MODE=app` the app calls Voyage instead.
- Reranking is on by default for *Describe it* and *Ask*, off for Smart search (`RERANK_SMART`). The presenter-only *Voyage AI* tab (`GET /api/voyage`) runs one `$vectorSearch` (3× candidates) and returns both the first-stage and the reranked order, plus the active embedding model, vector index type (`vector` / `autoEmbed`) and rerank model.
- Fuzzy matching (`FUZZY` in `pipelines.py`: `maxEdits 1`, `prefixLength 1`) applies to the lexical `text` clause on `name`/`description` and to autocomplete; identifier lookups are always exact.
- Keyword search and browse read the derived `product_families` collection; vector search, hybrid retrieval, autocomplete and identifier lookups read `products`. A product written outside `seed.py` / `sap_sync.py` (e.g. the live insert in `docs/live-insert/`) is found by meaning and SKU straight away, and by keyword search after `scripts/build_families.py`.
- Cart and checkout (`cart.py`) run as multi-document transactions on the inventory writer: add = conditional reservation + hold + slot + cart line; checkout = every hold still valid → held units become sales → order inserted → cart deleted. Expired holds are deleted by a TTL index and released by the change stream on `reservations`; remove and checkout write a release marker first, so that path can't release the units twice.
- Merchandising (`merch.py`): synonym groups are documents in `synonyms` (read by the search index's synonym mapping); pins are `search_rules` documents read per keyword search and applied as a constant-score `in` clause on `productId` inside `$search`.
- The Explain layer (`public/learn.js`) adds no API calls: lesson cards come from the profile (`discoveryExamples`, `rag.exampleQuestions`), and the "What just happened" steps are derived in the browser from each response's `strategy`, `debug`, `access` and timings.
- For the migration view (SAP → Cosmos DB → Elasticsearch today vs. one Atlas catalog), see `docs/SAP_AND_RAG.md` §1.
