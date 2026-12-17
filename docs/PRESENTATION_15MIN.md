# Product Catalog & Discovery on MongoDB Atlas — 15-minute prospect presentation

Audience: Masters Pharmaceutical (a McKesson company). Slides: [`presentation_15min.html`](presentation_15min.html) (open in a browser; ← / → to navigate, `N` for speaker notes, print to PDF for a handout).

> All products, manufacturers, accounts, prices and inventory in the demo are **fictional and synthetic**.

| # | Slide | Time |
|---|---|---|
| 1 | Title | 0:30 |
| 2 | What we heard → what we propose | 1:30 |
| 3 | Live demo | 7:00 |
| 4 | Why it works | 1:30 |
| 5 | Measured results | 1:30 |
| 6 | What production needs | 1:30 |
| 7 | Next steps | 1:00 |

---

## Slide 1 — Title (0:30)

**One catalog, one search platform: product discovery for Masters on MongoDB Atlas**

*Say:* "This is a working proof of concept on synthetic data. No real Masters products, prices or accounts."

## Slide 2 — What we heard → what we propose (1:30)

- **Today:** SAP → Cosmos DB → Elasticsearch. Three systems to keep in sync, and several calls per page for B2B and CT Catalog.
- **Target:** SAP → sync worker → **one Atlas cluster** holding product content, keyword search, semantic search and account prices.
- **No change:** SAP stays the system of record.

*Ask:* "Is this an accurate picture of today?"

## Slide 3 — Live demo (7:00)

Keep Presenter mode off for steps 1–5.

1. `atorvastatin` → one card per product, "6 options · 5 manufacturers". Switch pack size and manufacturer.
2. `large bulk bottles for high-volume counting` → click **Narrow down → Package type: Bottle**.
3. `4100001` → the SAP number without leading zeros opens the exact item.
4. Ask *"Do you carry atorvastatin in bulk bottles, and in what counts?"* → answer with SKU citations.
5. Public visitor → **Riverbend**: prices, delivery dates and availability appear, plus the reorder list, "In stock in other options" and **Add to order** (it holds the stock; **Submit order** sells it).
6. Turn Presenter mode **on** and open *Under the hood* on one product: the document, the index definitions and the exact query that ran. With **Explain** on, rerun step 2 and point at **What just happened**: the route, the searches that ran, how they were merged, and what this buyer may see.

## Slide 4 — Why it works (1:30)

- **One search box, four intents:** SKU lookup, keyword with facets, descriptive (hybrid) search, and questions.
- **Flexible model:** one `products` collection for 7 categories, each with its own attributes and a schema validator.
- **Prices and stock are kept separate:** prices in `offers`, stock in `inventory` (one document per distribution centre and SKU). The database itself blocks public access to them.
- **Safe by design:** clinical questions are refused, similar items are not presented as substitutes, and prices never go to the language model.

## Slide 5 — Measured results (1:30)

Measured on Atlas with 700 synthetic SKUs, Nov 2026:

- **Relevance:** descriptive search hit@1 **7/7**, P@5 **0.89**.
- **Median latency** from a remote laptop:
  - keyword search **121 ms**
  - family page **111 ms**
  - descriptive search **380 ms**, or **about 170 ms** with Atlas Automated Embedding
- **Coverage:** every query path uses an index, and 29/29 Atlas checks pass.

*Caveat:* the evaluation set is small and synthetic. These numbers need confirming on real Masters data and search logs.

## Slide 6 — What production needs (1:30)

- The real SAP extract fields, and CDC vs batch sync.
- License verification (state/DEA) mapped to buyer roles.
- Contract and GPO pricing rules.
- Relevance tuning on real logs, and capacity sizing.
- Out of scope: payment, invoicing, EDI and clinical decision support (the demo's order step only holds stock and turns it into a sale).

## Slide 7 — Next steps (1:00)

1. A working session to confirm the architecture and the SAP fields.
2. A pilot on a real catalog extract and a sample of search logs.
3. Agree success criteria: relevance, latency, and retiring the Cosmos + Elasticsearch hop.

---

## Before presenting

- Run in Atlas mode with Voyage so the badges are green (`PROFILE=masters-pharma DATA_MODE=atlas uv run python -m catalog_demo.server`). If any badge is amber, say the results are simulated.
- The Ask step needs an LLM configured (`LLM_GATEWAY_URL`, `AI_GATEWAY_API_KEY`, `LLM_PROVIDER`, `LLM_MODEL`; see `.env.example`). Without one, it uses a template answer and the badge is amber: say so, or skip it if time is short.
- Confirm the prospect's preferred company name for the title slide.
- Full 6-minute demo beats: [`DEMO_SCRIPT.md`](DEMO_SCRIPT.md).
