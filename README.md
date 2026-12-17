# Product Catalog & Discovery on MongoDB Atlas — reusable retailer demo

A runnable proof of concept showing how MongoDB Atlas supports a **flexible product catalog** and **product discovery**: keyword search, autocomplete, facets, exact SKU lookup, and **Atlas Vector Search** semantic discovery. It also includes a **gated buyer view**, **available to promise** (per-location stock, delivery and pickup dates, holds that expire, no overselling) and a **cart and checkout** that holds stock on add and sells it in one transaction. All retailer-specific rules live in a replaceable profile. **Northwind Trail Supply** (fictional outdoor gear, a consumer storefront with stores) is the default profile. **Masters Pharmaceutical** (a fictional wholesale pharmacy distributor) shows that the same code works for a very different retailer: select it with `PROFILE=masters-pharma`.

> All products, manufacturers, accounts, prices and inventory are **fictional and synthetic**. This is not a clinical, substitution or ordering tool.

## Implementations

The demo is implemented in **Python** (FastAPI, `pymongo` async, `httpx`). All commands run from the repository root.

## Quick start (no cluster needed)

Requires Python ≥ 3.11 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                                   # pymongo, FastAPI, uvicorn, httpx
uv run pytest                             # 164 focused checks
PROFILE=masters-pharma uv run scripts/sap_sync.py   # dry-run a sample SAP material-master delta (Masters only)
uv run python -m catalog_demo.server      # http://localhost:3000  (Northwind, mock mode; API docs at /api/docs)
PROFILE=masters-pharma uv run python -m catalog_demo.server
```

Mock mode is labeled in the UI with **amber** badges ("simulated Atlas Search", "SIMULATED vector search"). It runs the same service, access-control, and profile logic, and it shows the Atlas pipeline that *would* run. If `VOYAGE_API_KEY` is set in `.env`, mock mode embeds the catalog with Voyage at startup; add `EMBEDDING_PROVIDER=local` for an instant offline start.

## Atlas mode

1. Use a dedicated Atlas demo project and cluster (M10+ recommended; Atlas Search and Vector Search are also available on free and Flex tiers, subject to their limits). Allow your IP and create a DB user.
2. `cp .env.example .env` (in the repository root), then set `DATA_MODE=atlas` and either the three least-privilege URIs `MONGODB_URI_PUBLIC` / `_ACCOUNT` / `_WRITER` (recommended; see `docs/SECURITY_AND_OPERATIONS.md`) or a single `MONGODB_URI`. Optionally set `VOYAGE_API_KEY` to get real embeddings.
3. `uv run scripts/seed.py` for the active profile (Northwind by default; `PROFILE=masters-pharma uv run scripts/seed.py --count 15000` for full Masters scale). Each profile has its own database (`catalog_demo_<profile id>` unless `MONGODB_DB` is set). This creates `products` with a `$jsonSchema` validator, `offers`, `synonyms`, and B-tree indexes. It then checks that the validator rejects a bad record.
4. `uv run scripts/create_indexes.py`. This deploys the versioned search and vector indexes blue/green: it builds them next to the live ones, waits until they're READY, then switches the `catalog_meta.activeIndexes` pointer. The `--status`, `--rollback` and `--prune` flags manage versions. To review the definitions or paste them into the Atlas UI, run `uv run scripts/print_indexes.py` (written to `atlas/<profile>/`).
5. `uv run python -m catalog_demo.server`. The badges turn **green** for Atlas Search. Vector Search shows green only when the embeddings are real (Voyage).
6. Optional: `uv run scripts/atlas_smoke.py` runs 29 read-only checks against the cluster, and `uv run scripts/eval_semantic.py` scores discovery quality.

If you change the embedding provider, run steps 3–4 again, because the vector dimensions differ (local = 512, Voyage = 1024).

## Shopper experience (what a buyer sees)

- **One search box** (`/api/find`, `catalog_demo/experience.py`) that routes each query:
  - **SKU or SAP material number** → exact lookup.
  - **Short keyword query** → Atlas Search, with results grouped into product families plus facets.
  - **Descriptive query** (4+ content words) → hybrid keyword + vector search.
  - **Question** → grounded answer with SKU citations.
  - **No keyword matches** → closest semantic matches, with a clear note and "remove filter" chips.

  The technical tabs (Atlas Search / Describe it / Voyage AI / Ask), similarity scores, routing labels, timings and "Under the hood" are behind a **Presenter mode** switch.

## Presenter tabs

| Tab | Endpoint | What it shows |
| --- | --- | --- |
| **Smart search** | `/api/find` | The shopper's single box (routing above). |
| **Atlas Search** *(lexical · SKU)* | `/api/search` | Pure `$search`: weighted fields, synonyms, phrase boost, 1-edit fuzzy, autocomplete, facets, exact SKU lookup. No vectors and no Voyage calls, so it contrasts cleanly with the next two tabs. |
| **Describe it** *(Vector Search)* | `/api/semantic` | `$vectorSearch` with pre-filters, optionally reranked. |
| **Voyage AI** *(embed + rerank)* | `/api/voyage` | Model cards (embedding model and dims, who embeds — app or Atlas, active vector index type `vector`/`autoEmbed`, rerank model), the active vector index definition, and **one** `$vectorSearch` shown twice side by side: embedding-similarity order vs Voyage rerank order, with ▲/▼ rank changes and both scores. |
| **Ask** *(RAG)* | `/api/ask` | Grounded answer with SKU citations. |

**Explain mode (teaching layer, `public/learn.js`):** with Presenter mode on, the **Explain** switch (on by default, remembered in the browser) adds:
- a **Lesson** card per tab: the problem, how it works, example queries with *what to notice*, and the MongoDB features used;
- a **What just happened** panel under every result, built from the real response: route → searches → merge/rerank → what the persona may see, plain language first with the technical detail underneath;
- hover definitions on jargon (ANN/ENN, RRF, cross-encoder, TTL…) and a **Glossary**;
- an ATP **Read it** line and a **What this shows** note after each inventory action;
- in the cart, a lesson card (hold → sell → release) and a **What this shows** note after each add, quantity change, removal and checkout;
- one-line captions in **Under the hood**.

Untick it to present on a clean screen. The demo scripts (`docs/DEMO_SCRIPT*.md`) follow the same Problem → Show → Explain → Takeaway structure.

**Live auto-embedding beat:** `PROFILE=<id> uv run scripts/demo_autoembed.py` walks through (1) the current indexes and pointer, (2) the `autoEmbed` index definition, (3) creating it next to the live index, waiting until READY and cutting over. The running app follows the pointer, so refreshing the Voyage AI tab shows `autoEmbed` without a restart. `--yes` skips the pauses; `--back` rolls back to the previous (app-embedded) index. Start from an app-embedded index (`EMBEDDING_MODE=app uv run scripts/create_indexes.py`) so there is something to switch from.

**Live insert beat (Northwind, `docs/live-insert/`):** insert one new product (`NW-100321`, a solar lantern) during the session with mongosh or Compass, then find it by SKU, by keywords with a typo (`solar lantrn`) and by meaning (*"something to light up my campsite at night and recharge my mobile"*, none of whose words are in the product text). With an `autoEmbed` index there is no vector in the document and no embedding code: Atlas embeds it on insert, and it was searchable within ~10 s on Atlas. Run `scripts/build_families.py` after the insert so keyword search and browse, which read `product_families`, include it. The README in that folder has the run of show, expected results and cleanup.

## Available to promise (ATP) — Northwind stores, Masters distribution centres

"In stock" is not a promise. ATP is what can safely be committed to a new order, per SKU and location:

    ATP = on hand − reserved − safety stock        (0 where the location is not online-enabled)

Configured in the profile's optional `fulfillment` section:
- **Northwind:** Boulder, Denver, Fort Collins (not yet selling online) and the Salt Lake City DC; the member persona's `homeStore` is Boulder.
- **Masters:** two distribution centres, Columbus DC (1–2 days, cut-off 17:00 ET) and Reno DC (2–3 days, 15:00), delivery only. With `requiresAccount: true`, availability and delivery dates are restricted data: verified buyers see them, public visitors and pending accounts don't (`/api/availability` returns `gated`). `shipLabel: "Delivery"` replaces "Ship to home". The presenter's sale button at a DC reads **Phone/EDI order** (another channel, may use safety stock).
- **One source of truth:** with a `fulfillment` section, every availability shown comes from `inventory`, not from the offer's static `inventoryStatus`: the buy box, result-card dates, the family page's *All options* column and *In stock in other options*, and the reorder list (`AtpService.stock()`, one indexed `$in` query).
- **Source-system sync:** `scripts/sap_sync.py` replaces whole product documents, so it re-stamps each one's availability summary from its live inventory, and creates starting inventory (insert-only, `$setOnInsert`) for new SKUs, which are then orderable.

- **Two layers** (`catalog_demo/atp.py`):
  - `inventory` collection, one document per location × SKU (`onHand`, `reserved`, `safetyStock`, `onlineEnabled`, `atp`), with a `$jsonSchema` validator that rejects negative quantities and an index on `{sku, locationId}`. The buy box always reads these exact numbers.
  - A coarse summary on each product, `availability.pickupStores` / `availability.shipToHome`, rewritten (with its `product_families` document) **only when a location crosses zero**. It is declared as a normal profile facet ("Pickup today at") and a `vectorFilterFields` entry, so Atlas Search, browse and the `$vectorSearch` pre-filter use it without re-indexing on every sale.
- **No overselling:** a reservation is one conditional update, `findOneAndUpdate({_id, atp: {$gte: qty}}, {$inc: {reserved: qty, atp: -qty}})`. Two shoppers racing for the last units: exactly one matches. A POS sale is an update pipeline that recomputes ATP from the stored inputs; walk-in sales may use safety stock, online reservations can't.
- **Holds that expire** (`fulfillment.holdMinutes`, 15 on Northwind): each reservation also inserts a hold into `reservations` in the same transaction as the stock (and pickup slot). A **TTL index** on `expiresAt` deletes expired holds; a **change stream on `reservations`** with **pre-images** (`changeStreamPreAndPostImages`) receives the deleted hold and releases its units and slot in a transaction. The release is **idempotent**: it inserts a marker into `reservation_releases` keyed by the hold `_id`, so a redelivered event hits a duplicate key and changes nothing. Measured on Atlas: released 56 s after expiry (the TTL monitor runs about once a minute).
- **Search summary kept in sync by a change stream on `inventory`** (`catalog_demo/watchers.py`): only updates that touch `atp` are delivered; the handler recomputes the product's summary and rewrites products + `product_families` only if a location crossed zero (0.3–0.8 s on Atlas). Requests no longer do this themselves. Resume tokens are saved in `catalog_meta`; at startup a **reconciliation pass** fixes any drift, and the streams open from the cluster time taken *before* it, so nothing written meanwhile is missed. The streams use their own client without the API's `timeoutMS` (a long-lived cursor would otherwise be killed every 5 s) and `maxAwaitTimeMS: 1000`. `CHANGE_STREAMS=off` disables them; mock mode runs the same handlers inline. `GET /api/status` shows `changeStreamStats`.
- **Promise for the shopper** (`GET /api/availability?sku=`): "Pickup today at Boulder — 2 available · order within 3 h 10 min" (members see counts at their home store; guests see In stock / Low stock / Out of stock), the other stores, and "Ship to home — arrives Wed Dec 16–Fri Dec 18 · order within 1 h 58 min". A **📍 Pickup today at <home store>** chip filters any result list.
- **Cut-off times** (store-local, `fulfillment.timezone`): orders before a location's `shipCutoff` ship the same business day, later ones (and weekends) ship the next business day; arrival adds `transitDays` in business days. After a store's `pickupCutoff`, pickup becomes "tomorrow". The countdown is shown in the buy box.
- **Earliest delivery on result cards** (`GET /api/delivery?sku=…&sku=…`): after a results page renders, one batched, indexed `$in` query over the visible SKUs returns "🚚 Arrives Thu Dec 17" and, for members, "📍 Pickup today at Boulder". Dates depend on the clock, so they are computed per request and never stored in the search index.
- **Store pickup capacity** (`pickupCapacity` per store per day; Boulder 3, Denver 6): a reservation at such a store takes a unit of stock **and** one of that day's slots in `pickup_capacity` (`{_id: "BOU:2026-12-14", used, limit}`) inside **one multi-document transaction**: both or neither. The slot update is an upsert that only matches while `used + qty ≤ limit`; when the day is full the upsert collides on `_id` and the transaction aborts. When the slots are full (or after the pickup cut-off), the promise and the cards switch to "Pickup tomorrow", and a new pickup order, from the cart or **Reserve 1**, takes **tomorrow's** slot, so it matches what was promised. A pickup line in the cart keeps the day it booked.
- **Presenter simulation** (presenter mode, family page): the per-location arithmetic table (with today's pickup slots and each location's cut-offs) with **Reserve 1**, **POS sale** (**Phone/EDI order** at a DC), **Race** (two parallel reservations for all remaining units), the active **Holds** with **Expire holds now**, the product's stored search summary with a **Refresh** link, and **Reset this SKU** (also clears its holds and today's pickup slots). Together with the cart endpoints (`POST /api/cart/{add,update,remove,checkout,quick}`, see *Cart and checkout*) and merchandising (`POST /api/merch/{synonyms/add,synonyms/remove,pin,unpin}`), these are the only writes the API accepts (`POST /api/inventory/{reserve,sale,expire,reset}`); every other non-GET is still `405`. Disable with `INVENTORY_SIMULATION=off`. On Atlas they use `MONGODB_URI_INVENTORY`, else `MONGODB_URI_WRITER`, else `MONGODB_URI`. The breakdown is never returned with `AUTH_MODE=oidc`.
- **Not in scope:** order routing after checkout, carrier data and a customer-selected delivery date, a promise that checks whether tomorrow's slots are also full (the reservation itself refuses then), geo store search (`$geoNear`), and syncing from a real OMS / POS (the inventory change stream already picks up writes from any system). Stock is never embedded or sent to the LLM.
- **Product families:** results show one card per product (`productId`, for example "Atorvastatin calcium 20 mg Tablet") with "N options · M manufacturers". The **family page** has pack and manufacturer selectors (only dimensions that actually vary, without redundant ones), a details / all-options / documents tab set, provenance, and a buy box.
  - The **buy box** shows your price and availability, and for entitled accounts a quantity, pickup-or-delivery choice and **Add to cart / Add to order** (see *Cart and checkout*). Other personas see the button disabled with the reason.
  - It also shows **"In stock in other options"**: the same product in a different pack or from another manufacturer, explicitly *not* a therapeutic substitute.
- **"Narrow down" chips** turn query words into filters across all categories ("bulk bottles" → *Package type: Bottle*, *Handling: Bulk pack*; "refrigerated" → *Handling: Cold chain*). Active filters appear as removable chips.
- **Buyer tools:** a **Reorder list** (synthetic order history in `account_lists`, gated like prices and fetched with one indexed `$in` query; its **Add** buttons put the last quantity into the order) and ☆ favorites (stored in the browser for the demo).
- **Placeholder product images** (an icon per category, set in the profile) and a **Documents** tab (package insert, SDS and so on, labeled as samples).

## Cart and checkout (both profiles)

Hold on add, sell on checkout, release on expiry: each step is one atomic write, so the cart can never oversell (`catalog_demo/cart.py`).

| Step | Endpoint | What happens in MongoDB |
|---|---|---|
| **Add to cart** | `POST /api/cart/add?sku&qty&mode=pickup\|ship` | One transaction: the reservation's conditional update (`atp ≥ qty`), a hold in `reservations` (expires after `holdMinutes`: 15 min Northwind, 30 min Masters), a pickup slot for pickup lines, and `$push` of the line into the cart. Stock is held, not sold. |
| **Change quantity** | `POST /api/cart/update?line&qty` | One transaction: hold, stock (an update pipeline that adds the difference to `reserved` and recomputes ATP), slot and cart line move by the difference; the hold's timer restarts. More units need ATP to cover them; otherwise nothing changes. |
| **Remove** | `POST /api/cart/remove?line` | Releases the units now and writes the same `reservation_releases` marker the change stream uses, so its later release of the deleted hold is a no-op. |
| **Walk away** | — | The TTL index deletes the hold; the change stream on `reservations` gives the units back. The cart line shows *hold expired*; **Add again** re-reserves it. |
| **Checkout** | `POST /api/cart/checkout` | One transaction for the whole cart: each hold must exist and not be past `expiresAt`; its units become a sale (`onHand −qty`, `reserved −qty`, so ATP doesn't move); a `checkout` marker keeps the change stream from releasing them; the order is inserted into `orders` and the cart deleted. Any failure aborts everything. |
| Read | `GET /api/cart`, `GET /api/orders` | The cart with each line's hold status and countdown, current account price, line and cart totals, and fulfilment promise; the account's last orders. |

- **Who can buy:** personas entitled to account prices (Northwind member, Masters Riverbend/Summit), one cart per account (`carts._id = "cart:<accountId>"`). Where the profile allows guest checkout (`ordering.guestCheckout`, Northwind), a guest's cart belongs to the browser (`cart:guest:<token>`, a random token sent as `x-cart-token`) and is priced at the public list price. Masters has no guest checkout: others get `403` and `ordering.disabledReason`.
- **Where a line ships from:** pickup = the shopper's home store if it can promise the quantity (today, or tomorrow after the cut-off or when today's slots are full). Delivery = the ship-from location with enough ATP and the earliest arrival (Masters: Columbus before Reno).
- **Bounded cart:** `ordering.maxLines` (Northwind 20, Masters 50). The validator caps the `items` array with `maxItems`, and the add's upsert only matches while the cart has room (a full cart collides on `_id`, like the pickup slots). `expiresAt` + a TTL index remove abandoned carts after `cartTtlHours` (24 h / 72 h).
- **Validators:** `carts` (bounded lines, positive quantities, known locations) and `orders` (at least one line, positive quantities, non-negative prices); `orders` has an `{accountId, placedAt}` index for "recent orders".
- **In the UI:** a 🛒 header button with the unit count; a cart dialog with − / + per line, live hold countdowns, **Remove**, the total and **Place order** / **Submit order**, then an order confirmation and recent orders. In presenter mode: **Let holds expire now** (to show a refused checkout), the MongoDB operation behind each action, the raw cart document, and, with Explain on, a lesson card and a *What this shows* note per action.
- **Not in scope:** payment, addresses, taxes, invoicing, EDI 850/855, order changes after checkout, and returns. `CART=off` disables the write endpoints.
- **ATP verified on Atlas (Dec 16 2026, both profiles):** the ATP rule holds on every inventory document (1,400 Masters, 1,280 Northwind); stored search summaries match inventory; a race for the last units has exactly one winner; a sale from another channel may use safety stock while an online reservation can't; an expired hold is deleted by the TTL index and released by the change stream (15 s and 36 s after expiry); selling out triggers the summary rewrite (Masters `shipToHome`, Northwind `pickupStores` and the pickup filter); Masters gating for public and pending personas; family options, alternatives and the reorder list match ATP.
- **Cart verified on Atlas (Dec 16 2026, both profiles):** add, quantity change, refused over-quantity with inventory untouched, three concurrent adds for the last units (exactly one held, ATP never negative), checkout refused with an expired hold (other line still held, no order), remove, checkout (on hand −n, reserved −n, ATP unchanged, order written, cart deleted), and no stray release by the change stream afterwards.

## Pricing, identifiers and quick order

- **Public list price (Northwind, `pricing.listPrice`):** every product carries a public `listPrice` (generated 12% above the base price), shown to everyone. Members see their offer price as a saving (list price struck through, their price, "save 18%"), and the cart shows the total saved. Variant price factors (`priceFactors` on a synthetic pool) make a 4-person tent cost more than a 1-person one. Prices are never embedded.
- **Store picker (Northwind):** the buy box offers pickup at any online pickup store (the shopper's store first), not just the home store.
- **NDC (Masters, `catalog.ndc`):** every product has a fictional National Drug Code in 5-4-2 form (the `99` labeler prefix marks them synthetic). It is an identifier: typed with or without dashes it goes to the exact lookup, served by a **unique sparse** `ndc` index (1 key, 1 document examined on Atlas). It shows on cards and the product page. Existing databases: `uv run scripts/backfill_ndc.py`, then `create_indexes.py`.
- **Price per unit (Masters, `pricing.unitPrice`):** "$0.08 / tablet · 100 per pack" on cards, the buy box and the All-options table, so a 30-count bottle can be compared with a 1000-count one.
- **Quick order (Masters, `ordering.quickOrder`):** ⚡ in the header. Paste up to 50 lines of "NDC or SKU, quantity"; identifiers are resolved with exact lookups, availability for all lines comes from **one** `$in` query on `inventory`, then each available line is held in its own reservation transaction. Per-line results say what was held and why the rest wasn't (`POST /api/cart/quick`).

## Merchandising (presenter mode, both profiles)

What a business user can change without a developer, a re-index or a deploy (**Merchandising** in the presenter strip, `catalog_demo/merch.py`):
- **Synonyms:** add or remove a group ("flashlight, headlamp"). Groups are documents in the `synonyms` collection, which the Atlas Search index reads through its synonym mapping. Measured on Atlas: "flashlight" went from 0 to 6 products 4–10 s after the edit. The in-memory list behind mock-mode scoring and the "Narrow down" suggestions is kept in step.
- **Pins:** on keyword results, **📌 Pin for "tent"** on a card. Rules are documents in `search_rules` (one per normalised query, up to 10 pins). Each search reads its rule and adds a constant-score `in` clause on `productId` inside `$search`, so pinned products lead, carry a 📌 badge and are listed in *What just happened*, while category and facet filters still apply. Pins apply to keyword search (Atlas Search tab and short Smart-search queries).
- On by default with demo personas, off with real identities (`MERCHANDISING=on|off`); it would need its own authorisation in production. Writes use the inventory/writer user.

## Architecture

Rendered diagrams (solution overview, Smart search routing, request path): [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

```
 Upstream systems of record (simulated: SAP)            MongoDB Atlas                                 Demo app (Python 3.11+, FastAPI)
 ┌───────────────────────┐   seed / sync    ┌──────────────────────────────────────┐   ┌──────────────────────────────────────────┐
 │ ERP item master       │ ───────────────▶ │ products   (public content only)     │◀──│ catalog service (catalog.py)              │
 │ PIM / catalog content │                  │  • core fields + attributes{} + flags │   │  • SKU pattern → exact find (deterministic)│
 │ Embedding provider    │ ── embeddings ─▶ │  • embedding[] + embeddingMeta        │   │  • keyword → 1× $search (+facets, count)   │
 │ Pricing engine        │ ───────────────▶ │ offers     (accountId+sku, restricted)│   │  • semantic → embed query → $vectorSearch  │
 │ Customer/account sys. │                  │ synonyms   (Atlas Search synonyms)    │   │  • access.py: persona→role→allowed fields  │
 └───────────────────────┘                  │ Search idx: catalog_search            │   │  • offers joined ONLY for entitled roles   │
                                            │ Vector idx: catalog_vector            │   └──────────────▲───────────────────────────┘
                                            └──────────────────────────────────────┘                  │ JSON API (/api/*)
                                                     profiles/<retailer>/profile.json ───────────▶  Browser UI (public/)
```

**Data flow:** profile + synthetic templates → generator → validated product documents → embedding text (public fields only) → embeddings → `products`. Offers are generated per fictional account → `offers`. At query time, the server identifies the caller (`identity.py`): from the demo persona header (`AUTH_MODE=demo`) or from a verified OIDC bearer token (`AUTH_MODE=oidc`, see `docs/SECURITY_AND_OPERATIONS.md`). It resolves persona → role → entitlement from the profile, runs Atlas queries that project **public fields only**, and adds `offers` fields only when the role allows it.

**Stack choice:** Python with FastAPI, the official `pymongo` driver (≥ 4.13, using its native async `AsyncMongoClient`; BSON float32 vectors need ≥ 4.10) and `httpx` for the Voyage and LLM APIs, plus a vanilla HTML/JS front end with no build step. Pipelines are plain Python dicts that read almost exactly like the MQL in the Atlas docs. Python code paths below are relative to `catalog_demo/`.

## Data model

`products` (one document per SKU; the stable `productId` groups package variants):

```json
{
  "_id": "MP-100001", "sku": "MP-100001", "productId": "MPP-01081", "retailerId": "masters-pharma",
  "category": "generic-drugs",
  "name": "Amlodipine besylate Tablet 5 mg — Individually sealed unit-dose pouches, 100 count",
  "brand": "Generic", "brandGenericDesignation": "Generic", "activeIngredient": "Amlodipine besylate",
  "manufacturer": "Duskmere Labs",
  "description": "Generic Amlodipine besylate 5 mg Tablet supplied as …",
  "attributes": { "dosageForm": "Tablet", "strength": "5 mg", "packageType": "Unit-dose pouch",
                  "packageDescription": "Individually sealed unit-dose pouches, 100 count", "packCount": 100 },
  "handlingFlags": ["Unit dose"],
  "status": "active",
  "sources": { "erp": { "itemId": "ERP-100001", "syncedAt": "…" }, "pim": { "contentVersion": 2, "syncedAt": "…" } },
  "embedding": [/* 512 or 1024 floats */],
  "embeddingMeta": { "model": "voyage:voyage-4-lite", "dims": 1024, "sourceHash": "…", "embeddedAt": "…", "simulated": false },
  "updatedAt": "…"
}
```

- **Core fields** are typed and required by the validator. **`attributes`** varies by category; for each category the validator requires only the keys marked `required` in the profile (`oneOf` per category). New optional attributes need no migration (see `docs/PROFILE_GUIDE.md`).
- **`offers`** is kept separate on purpose: `{ _id: "ACCT-1001:MP-100001", accountId, sku, productId, price, currency, inventoryStatus, quantityBand, effectiveAt, source }`. (`inventoryStatus` / `quantityBand` are the ERP's coarse availability projection; with a `fulfillment` section the UI shows stock from `inventory` instead; see *Available to promise*.) It has a different owner (the pricing engine and ERP), a different update rate, and a different access boundary. It has a unique index on `{accountId, sku}`. The validator also rejects restricted keys placed on product docs.
- **`product_families`** (derived, computed pattern): one document per product family (`_id` = `productId`) holding the family's shared `title`, `category`, `variantCount`, `variantManufacturers`, `leadSku`, and the **union** of its active variants' searchable values (names, SKUs, attributes, handling flags, …). Keyword search and browse run on this collection, so totals, facet counts and pages are per family and every family is reachable by paging. It's rebuilt from `products` by `seed.py`, by `sap_sync.py` for the families it touches, or on demand with `uv run scripts/build_families.py`. The UI shows "N products"; SKU counts are on the family page.
- **Merchandising** uses `synonyms` (read by the search index) and `search_rules` (pins per query).
- **Stock, carts and orders** have their own collections: `inventory` (one document per location × SKU), `reservations` (holds, TTL), `pickup_capacity`, `reservation_releases`, `carts` (one bounded cart per account, TTL) and `orders`; see *Available to promise* and *Cart and checkout*.
- **Why not embed offers in products?** Thousands of accounts × SKUs would create unbounded arrays, and every price change would rewrite catalog documents. A simple projection query by `accountId` is also easier to secure.

## Indexes (generated from the profile — `pipelines.py`)

- **`catalog_search`** (Atlas Search, `dynamic: false`, `lucene.standard`):
  - `string` on profile search fields (name, activeIngredient, brand, manufacturer, description, handlingFlags, attributes.*).
  - `autocomplete` (edgeGram 2–15) on name, activeIngredient, brand, sku, and productId.
  - `token` on every facet path, `category`, `status`, `sku`, `productId`, and `name` (used for sort).
  - A synonym mapping `catalog_synonyms` that reads from the `synonyms` collection.
- **`catalog_family_search`**: the same mappings on `product_families`, used by keyword search and browse. A family matches a filter when any of its variants does.
- **Card variant:** each family card shows one SKU. Browse picks, with a `$lookup` into `products` (served by `{productId, _id}`), the SKU matching the most active filters, then the lowest SKU. With a query, a second `$search` on `catalog_search`, restricted with `in` to the page's families (≤ 24), picks the most relevant SKU that satisfies every filter (2 round trips).
- **Paging:** numbered pages use `$skip` over families. The API also returns `nextPageToken` (`$meta: "searchSequenceToken"`); pass it back as `after=` for cursor paging with `searchAfter`. Both were checked on Atlas to return every family exactly once, in the same order.
- **Query (one round trip):** `$search` uses the `facet` collector around a `compound` operator, followed by `$facet { docs: [$skip, $limit, $project], meta: [$replaceWith: "$$SEARCH_META"] }`. This returns the results page, facet buckets and total count in a single call. `compound.should` has one weighted `text` clause per boost tier, not per field (8 clauses instead of 17), each using synonyms. It also has a `phrase` boost, a fuzzy `text` clause (`maxEdits: 1`, `prefixLength: 1` on `name` and `description`, boost 0.5, so a single typo after the first letter still matches — `tentt`, `hedlamp` — but ranks below exact hits) and `autocomplete` (also fuzzy, same `FUZZY` setting in `pipelines.py`). Mock mode approximates the same rule (one insertion, deletion, substitution or adjacent swap; words of 3+ letters). `compound.filter` holds `equals` clauses for category, status and facets, so filters decide what is included and scoring decides only the order. Facets use `type: "string"` on `token` fields. Counts use `count: { type: "lowerBound", threshold: 1000 }`, which is exact up to 1,000 and cheaper above that; the UI shows "1,000+".
- **`catalog_vector`** (Vector Search): `vector` on `embedding` (`cosine`, 512 local or 1024 Voyage dims, `scalar` quantization), plus `filter` fields from `profile.vectorFilterFields`. The query is `$vectorSearch` as the first stage, with an MQL pre-filter (`$eq` / `$in` / `$and`). A small **query planner** (`vector_plan()` in `catalog.py`) chooses the mode from cached category counts:
  - pre-filter keeps < 5% of the catalog (for example Vaccines or Specialty) → **exact (ENN)** search, so recall isn't lost to approximate search;
  - broad category plus attribute filters → ANN with `numCandidates = 40 × limit`;
  - otherwise → ANN with `20 × limit` (capped at 10,000).

  The chosen mode is shown as a chip above semantic results and in the debug output. Filters on fields not indexed for vector filtering are dropped and greyed out in the UI.
- **B-tree (`product_indexes()` in `pipelines.py`):** `_id` is the SKU, so SKU lookups use the built-in `_id` index and no duplicate `sku` index is created. `productId`, `sapMaterialNumber` (unique) and `{status, category}` are indexed, so every `$or` branch of the identifier lookup and the SAP sync's lookup by material number are indexed. `offers {accountId, sku}` (unique). `offers` also has its own `$jsonSchema` validator: numeric price ≥ 0, ISO currency, status enum, date `effectiveAt`.
- **Aggregation:** `$match` → `$group` gives the category counts. Result shaping uses `$project` with the profile's public-field whitelist plus `$meta` scores.

**Verified against current MongoDB docs (Nov 2026):**
- `$vectorSearch` syntax and limits: must be the first stage, `numCandidates` ≤ 10,000, filters must use indexed `filter` fields. BSON float32 vectors need PyMongo ≥ 4.10.
- Atlas **Automated Embedding** (`autoEmbed`) is GA (Aug 2026) and supported here with `EMBEDDING_MODE=atlas` (see Embeddings).
- Hybrid fusion: `$rankFusion` requires MongoDB 8.0+ (`$scoreFusion` 8.3+). The interactive Atlas Search and Describe-it tabs stay separate, visible paths with shared filters. **RAG retrieval** is hybrid. In Atlas mode on 8.0+ it uses a single `$rankFusion` query (vector + limited `$search`, with `$project` applied after fusion). On older clusters, or in mock mode, it runs two parallel results-only queries (no facets or count) fused with the same RRF formula (k = 60) in app code. This is detected from `buildInfo` and can be overridden with `HYBRID_FUSION=server|app`.

## Embeddings

- **Input:** `embedding_text()` (`text.py`) combines name, category, type, ingredient, labeled attributes, handling flags, and description. It uses **public content only**, so vectors never encode price or stock. Queries are embedded with `input_type=query` and documents with `input_type=document`.
- **Storage:** in Atlas, vectors are stored as BSON `binData` float32 (vector subtype) by default. That's about 4 KB per 1024-dim vector instead of about 15 KB as an array of doubles (≈ 180 MB → ≈ 60 MB at 15,000 SKUs). Atlas Vector Search indexes this format directly, and queries still send plain float arrays. Set `EMBEDDING_STORAGE=array` to see readable vectors in Compass.
- **Providers:** Voyage AI `voyage-4-lite` (1024 dims, configurable) when `VOYAGE_API_KEY` is set. Otherwise a **simulated** local embedder: hashed tokens, bigrams, and the profile's `semanticHints` concepts. It runs offline and is deterministic, but it is **not** a learned model. The UI, the API `status`, and `embeddingMeta.simulated` all say so.
- **Refresh:** `embeddingMeta.sourceHash` is a hash of the embedding text. In production, re-embed when the hash changes, for example with a change stream or Atlas Trigger on `products` that queues changed SKUs to an embedding worker. Re-embed everything when the model changes. Atlas does not do this automatically for app-generated vectors.
- **Model check at startup (Atlas mode):** the app reads `embeddingMeta` from a stored product and compares it with the query model. A dimension mismatch stops startup; a different model (outside the voyage-4 family, which shares one embedding space) logs a warning and is reported in `status.embeddingCheck` and on the UI badge's tooltip.
- **Quantization:** the vector index uses `quantization: "scalar"` (int8 in the search graph, about 4× less search-node memory; full-fidelity vectors stay on disk). Set `VECTOR_QUANTIZATION=binary` for the smallest footprint or `none` for full precision. Changing it gives the index a new versioned name, so `create_indexes.py` rebuilds it alongside the live one and cuts over safely.

### Two ways to generate embeddings (`EMBEDDING_MODE`)

| | `app` (default) | `atlas` — Automated Embedding |
|---|---|---|
| Who embeds documents | the app (`seed.py`, `sap_sync.py`) calls Voyage and stores `embedding` (binData float32) | Atlas embeds `embeddingText` at index build and on every insert/update (change streams) |
| Vector index | `vector` on `embedding` | `autoEmbed` on `embeddingText` (`voyage-4-large`, 1024 dims, `scalar`, cosine) + the same `filter` fields |
| Query | app embeds the query, sends `queryVector` | app sends the query **text** (`query`); Atlas embeds it with the index's model |
| Voyage key needed for | documents + queries (+ reranking) | reranking only |

Every product stores `embeddingText` (the public text that's embedded), so both modes use exactly the same input. The mode is recorded in the blue/green pointer (`catalog_meta.activeIndexes.vectorMode`) and running apps follow it, so switching is an index cutover with no restart: `EMBEDDING_MODE=atlas uv run scripts/create_indexes.py`, and `--rollback` returns to the previous index and mode. For data loaded earlier, `uv run scripts/backfill_embedding_text.py` adds `embeddingText`. Dedicated clusters (M10+) need storage auto-scaling on.

Measured on Atlas (Nov 17 2026, M20, 701 SKUs): the `autoEmbed` index built in about a minute, retrieval quality was identical to app-side `voyage-4-large` (same model, same text: vector hit@1 7/7, P@5 0.89 with reranking, 6/7 and 0.80 without; smoke 29/29), and semantic search from a remote laptop took a median of **~170 ms instead of ~400 ms**, because the query is embedded inside Atlas instead of on a separate round trip to Voyage.

## Reranking

When `VOYAGE_API_KEY` is set, semantic and hybrid (RAG) retrieval add a second stage: fetch 3× the requested results, then re-score them with Voyage AI **`rerank-3`** (a cross-encoder that reads the query and each product's embedding text together) and keep the best. Each result keeps its first-stage score (`similarity` / `rrf`) and gains `rerankScore`; `debug.rerank` shows the model, candidate count and latency. If the rerank call fails, results come back in first-stage order. Settings: `RERANK=off`, `VOYAGE_RERANK_MODEL` (`rerank-3` or `rerank-3-lite`), `RERANK_CANDIDATES_FACTOR` (default 3). Keyword search and exact identifier lookups are not reranked.

**Defaults:** reranking is on for Describe it and Ask (RAG), and **off for Smart search** (set `RERANK_SMART=on` to change), because Smart search's recognised-attribute signal already does most of the reranker's work (table above).

**Per-request switch (Smart search, Describe it and Ask/RAG):** in presenter mode, a **Rerank** checkbox appears next to the badges on those tabs when a reranker is configured. Toggling it re-runs the current query with or without the rerank stage, so you can compare live. Over the API, add `rerank=0` or `rerank=1` to `/api/find`, `/api/semantic` and `/api/ask`; without it the server default applies (on when `VOYAGE_API_KEY` is set and `RERANK` isn't `off`). When skipped, `debug.rerank` says `"skipped": "disabled for this request"`. Good demo query for Describe it: *"fine needle syringes with small barrels for drawing up insulin"*. Vector search alone ranks the 0.5 mL 30G syringe first; reranking moves the 0.3 mL 31G one (finest needle, smallest barrel) to the top.

Measured on Atlas (Nov 17 2026: MongoDB 9.0.7, `voyage-4-large` documents, scalar-quantized vector index, 701 SKUs, `uv run scripts/eval_semantic.py`, 7 labeled queries):

| Retrieval | Without reranking | With `rerank-3` |
|---|---|---|
| Pure vector | hit@1 6/7, P@5 0.80 | **hit@1 7/7, P@5 0.89** |
| Hybrid (`$rankFusion`) | hit@1 6/7, P@5 0.80 | **hit@1 7/7, P@5 0.89** |
| Smart (hybrid + recognised attributes) | hit@1 7/7, P@5 **0.89** | hit@1 7/7, P@5 0.86 |

Reranking adds about 250 ms per query (15 candidates → 5). For smart search, the recognised-attribute signal already does much of what the reranker does; one query ("repackaging medications into blister cards") drops from 0.8 to 0.6. `uv run scripts/atlas_smoke.py`: **29/29**.

## Code layout

```
catalog_demo/
  jsutil.py          JS-compatible helpers (String(), toFixed, Math.round, JSON.stringify, localeCompare)
  env.py profile.py schema.py text.py embed.py generate.py vectors.py fusion.py access.py evaluate.py
  identity.py        who is calling: demo persona header or verified OIDC token → persona
  audit.py           one JSON audit line per request that returns account fields
  pipelines.py       Atlas Search / Vector Search index definitions + aggregation pipelines
  engines/mock.py    in-memory simulation (labeled SIMULATED)
  engines/atlas.py   real Atlas queries; two least-privilege clients; blue/green index pointer
  catalog.py         search routing, ANN/ENN planning, hybrid retrieval, persona shaping
  experience.py      single search box, family pages, reorder list, filter suggestions
  rag.py             grounded answers with verified citations
  atp.py             available to promise: inventory, holds, pickup slots, delivery dates
  cart.py            cart and checkout on top of ATP (hold → sale), guest carts, quick order, orders
  merch.py           merchandising: synonym edits and pinned results (search_rules)
  watchers.py        change streams: search summary sync, expired-hold release
  sync/source_sync.py  SAP delta planning
  server.py          FastAPI app
public/
  index.html styles.css   storefront shell, no build step
  app.js             search tabs, family page, buy box / ATP simulation, Under the hood
  learn.js           Explain mode: lesson cards, "What just happened" steps, glossary, ATP notes
scripts/  tests/
docs/live-insert/    product + mongosh queries for the live insert beat
```

## Deliverables in this repo

| Path | What |
| --- | --- |
| `profiles/masters-pharma/` | Wholesale pharma profile (`PROFILE=masters-pharma`) + synthetic templates (7 categories, 15,251 max SKUs); stock at two distribution centres (Columbus, Reno), delivery only, visible to verified buyers; ordering enabled |
| `profiles/northwind-outdoor/` | **Default profile**, fictional outdoor-gear retailer: 8 categories (tents, footwear, packs, sleeping bags, jackets, stoves & cookware, water treatment, headlamps), 360 max SKUs (320 by default), natural-language product descriptions written to show lexical vs semantic vs rerank differences |
| `catalog_demo/` | profile loader, generator, validator, embeddings, pipelines, Atlas & mock engines, access rules, FastAPI server |
| `scripts/` | `seed.py` (`--count`, `--dry-run`), `create_indexes.py`, `build_families.py`, `backfill_embedding_text.py`, `backfill_ndc.py`, `print_indexes.py`, `eval_semantic.py`, `sap_sync.py`, `atlas_smoke.py`, `demo_autoembed.py` (presenter walk-through: create an `autoEmbed` index live) |
| `tests/` | 164 pytest checks (cart and checkout: `tests/test_cart.py`; merchandising: `tests/test_merch.py`) |
| `public/` | Demo UI (accessible labels, ARIA combobox autocomplete, loading/empty/error states) with a presenter-only **Explain** teaching layer (`learn.js`) |
| `atlas/masters-pharma/` | Generated index, validator, and synonym definitions (1024-dim Voyage and 512-dim local vector indexes; regenerate with `print_indexes.py`) |
| `docs/DEMO_SCRIPT.md` | 6-minute presenter script (Masters), each beat as Problem → Show → Explain → Takeaway |
| `docs/DEMO_SCRIPT_NORTHWIND_VOYAGE.md` | Presenter script for Northwind (≈12 min, 6-min short path), same beat structure plus an audience FAQ: Atlas Search vs Vector Search, Voyage AI embeddings + reranker, live `autoEmbed` index, live insert, RAG with Claude or OpenAI, available to promise (delivery dates, cut-offs, pickup capacity, no overselling) |
| `docs/live-insert/` | A product to insert live (Extended JSON for Compass, mongosh script with stock) and the queries that find it by SKU, words and meaning |
| `docs/PRESENTATION_15MIN.md`, `docs/presentation_15min.html` | 15-minute prospect presentation (Masters) and its self-contained HTML slide deck |
| `docs/PROFILE_GUIDE.md` | How to reuse for another retailer |
| `docs/SECURITY_AND_OPERATIONS.md` | Least-privilege DB users (database-enforced price boundary), blue/green search-index deployment, verified identity (`AUTH_MODE=oidc`) and the price-access audit log |
| `docs/SAP_AND_RAG.md` | SAP source-of-record mapping and sync, Elasticsearch/Cosmos → Atlas target architecture, RAG design |
| `catalog_demo/sync/source_sync.py`, `scripts/sap_sync.py`, `profiles/masters-pharma/sap-delta.sample.json` | SAP delta → validated upserts, selective re-embedding, discontinue |
| `catalog_demo/rag.py` | Optional RAG: hybrid retrieval (RRF), grounded prompt, citation verification |

## Test results

**Dec 16 2026 (latest):** `uv run pytest` → **164/164 pass** (about 18 s, mock mode), adding guest checkout at list price, member savings, NDC lookup and its sparse index, quick-order parsing and per-line results, synonym edits changing search live, and pins (lead, respect filters, per normalised query, gated off with real identities). On Atlas: NDC lookups (with and without dashes, 1 key / 1 document), quick order, guest checkout, a synonym edit live in 4–10 s, pins via `$search in` + constant score, filters still applied. (One unreproduced single failure was seen once during development; three repeat runs were clean.)

**Dec 16 2026:** `uv run pytest` → **151/151 pass** (about 16 s, mock mode), including 14 cart and checkout checks: holds and cart lines written together, refused adds and quantity changes leave everything unchanged, remove and checkout can't be released twice, an expired hold makes checkout refuse the whole cart, pickup slots, the bounded cart, Masters' delivery-only DCs and gated availability, the HTTP endpoints and `CART=off`. The Explain layer (`public/learn.js`) is front-end only and has no pytest checks; it was checked by rendering its step explanations against real API responses from both profiles (mock mode) and in a headless browser (Northwind). The live insert beat (`docs/live-insert/`) was rehearsed on Atlas (`autoEmbed` index, `voyage-4-large`): the new product was found by SKU at once, and within ~10 s by `$search` (`solar lantrn`, #1) and `$vectorSearch` (#1, similarity 0.82 vs 0.77 for the next product), in the app's Describe it and Ask tabs, and after `build_families.py` in keyword search.

**Python (Nov 17 2026):** `uv run pytest` → **105/105 pass** (about 5 s, mock mode). When it was ported from an earlier Node.js version (since removed), it was checked to match it:
- Same profile and seed produce the same products, offers and reorder lists (3,000 products, 6,000 offers), and the simulated embeddings are bit-for-bit identical.
- 25 API requests in mock mode return the same JSON (rankings, facets, debug pipelines), except timing fields.
- All 8 generated Atlas definition files and the versioned index names are identical.
- `eval_semantic.py` gives the same scores in mock mode, and `atlas_smoke.py` passes **29/29** on Atlas with the same quality numbers as the Node.js smoke test.

The history below was measured with the earlier Node.js version, before the port. The Python version reproduces its results.

**Earlier Node.js test history:** **75/75** at the time of the runs below. Twelve checks (now `tests/test_experience.py`) cover: titles shared per family; family axes and access; grouped results; single-box routing including refusal; filter suggestions; and the reorder-list boundary over HTTP. Before those, **63/63**: Twelve checks cover review items 5–8: binData float32 round-trip and size; ENN, ANN 20× and ANN 40× planning; results-only hybrid retrieval; the `$rankFusion` pipeline shape; and `lowerBound` counts. Before those, Three checks were added after the MongoDB review: every identifier `$or` branch is indexed and SKU uses `_id`; the grouped text clauses cover every weighted path exactly once; and the offers validator rejects bad records. The keyword-pipeline test now asserts a single round trip. The 15 new checks cover: SAP material numbers and provenance; lookup with or without leading zeros; field-map coercion; a sample delta producing an update with re-embed, an insert, a discontinue and a rejection; identical deltas being no-ops; RAG answers citing only retrieved SKUs; hybrid retrieval finding exact keyword matches; prices and stock never appearing in the prompt for buyers; fabricated citations being flagged; clinical questions refused before generation; and `/api/ask` over HTTP. The original 33 checks cover:
- Profile validity, and detection of a field listed as both public and restricted.
- The generator is deterministic, covers all categories, stays schema-valid, never writes restricted fields onto product docs, and can produce 15,000 unique SKUs (~0.1 s).
- Keyword: ingredient ranking, `unit dose` ranking, `ud` synonym, autocomplete, category + attribute filters, category-adaptive facets.
- Exact SKU: case-insensitive and deterministic. An unknown SKU returns 0 results (no fuzzy guess). A SKU typed into semantic search goes to exact lookup.
- Access boundary: public, pending, unknown, and missing personas get no restricted values (in the service and over HTTP). Buyers get only the configured keys, and the two accounts get different prices. Northwind members get `price` + `inventoryStatus` only.
- Semantic: 7 labeled Masters queries and 6 Northwind queries; pre-filters respected; clinical queries refused; disclaimer and simulated label present.
- Fuzzy (added Dec 2026): `FUZZY` is `maxEdits 1 / prefixLength 1`; the mock matches `tnet` / `tentt` but not `rent`. Voyage AI tab (`voyage_compare`): one vector search, first-stage vs reranked order, model and index info, no-reranker fallback.
- Atlas definitions: every facet path is mapped as `token`; `$vectorSearch` is the first stage and only uses indexed filters; the keyword `$project` excludes restricted fields and embeddings.

`uv run scripts/eval_semantic.py` (simulated embeddings, 700-SKU seed): **hit@1 7/7, mean P@5 0.94** (the prefilled-syringe query scores 0.60 because only 3 matching SKUs exist in the seed). Northwind (original 2 queries, 140-SKU catalog): hit@1 2/2, P@5 0.90 — rerun after the Dec 2026 expansion to 6 queries / 320 SKUs.

### First Atlas run (Nov 16 2026: MongoDB 9.0.7, Voyage `voyage-4-lite` via the Atlas-issued key, 700 SKUs) — `uv run scripts/atlas_smoke.py`
- **Infrastructure: 15/15 pass.**
  - Seed and validator rejection work, and both search indexes became queryable.
  - Vectors are stored as `binData` float32 (4,098 bytes each).
  - Browse with `sort` + facet collector works in one round trip.
  - Keyword search, synonyms (`ud`), fuzzy (`atorvastatn`), autocomplete and facet filters all work.
  - Exact SKU lookup, and SAP material number without leading zeros, work. Identifier `explain` shows 1 key / 1 doc examined (no COLLSCAN).
  - The public vs buyer boundary holds.
  - Exact (ENN) vector search runs on the Vaccines filter, and `$rankFusion` runs in one round trip with `scoreDetails`.
  - Clinical queries are refused.
  - Typical latency is 100–700 ms from this laptop to the shared cluster.
- **Semantic relevance with real embeddings — first run:** vector hit@1 5/7, P@5 0.60; hybrid hit@1 3/7.
- **After tuning (same day):**
  - **Embedding text** leads with packaging, presentation and handling, and the profile turns handling flags into plain-language phrases (`embedding.leadAttributes`, `embedding.flagPhrases`).
  - **Near-duplicates are grouped** (`search.collapseField: "name"`), using an aggregation `$group` after `$vectorSearch` / `$rankFusion` with 4× over-fetch. Cards show "also from N other manufacturers".
  - **Hybrid** uses weights 0.7 vector / 0.3 keyword, and the lexical branch only receives the question's content words (`keywordify`).
  - **Result:** vector hit@1 5/7, P@5 0.66; **hybrid hit@1 5/7, P@5 0.66** (up from 3/7, 0.46).
- **Fixing the two misses (Nov 16 2026).** Two general changes, both measured on Atlas with `uv run scripts/eval_semantic.py` and `uv run scripts/atlas_smoke.py`:
  1. **Embedding model:** `voyage-4-large` for documents *and* queries.

     | | voyage-4-lite | voyage-4 | voyage-4-large |
     |---|---|---|---|
     | Pure vector hit@1 / P@5 | 5/7 · 0.66 | 5/7 · 0.69 | **6/7 · 0.80** |

     It fixes the prefilled-syringe miss. Embedding documents with large and queries with lite (allowed within the voyage-4 family) scored *worse* (5/7), so both use large. Query-embedding latency was about 175 ms for both. Large costs more per token; confirm pricing for the full catalog.
  2. **Recognized attributes as a third hybrid signal:** the catalog values the "Narrow down" logic finds in the query (for example "bulk bottles" → *Package type = Bottle*, *Handling = Bulk pack*) become a third `$rankFusion` input. That input is an `equals`-on-`token` `$search`, so products matching more recognized values rank higher. It's a **soft** signal: it re-ranks and never removes results (tested).
     - Weights `{ vector: 0.6, keyword: 0.2, attributes: 0.25 }`, chosen from a sweep on Atlas at full Smart-search depth. Attribute weights 0.2–0.3 all gave 7/7; 0.4 let a lexical match ("Blister card" drug packs) outrank the semantic intent of "supplies for repackaging…".
- **Result on Atlas (voyage-4-large, 700 SKUs):**
  - **Smart search hit@1 7/7, P@5 0.89.**
  - Pure vector 6/7 · 0.80; hybrid without attributes 6/7 · 0.80.
  - `atlas:smoke` passes **27/27**.
  - "large bulk bottles…" now returns bulk bottles first. Pure vector still returns vials and cups, which is why Smart search adds the attribute signal.
  - The prefilled-syringe query's P@5 of 0.6 is the ceiling: only 3 such families exist in the 700-SKU seed.
  - **Caveat:** 7 labeled queries is a tiny, synthetic set, and the weights were picked on it. Validate on real Masters search logs before treating these numbers as representative.
- Note: `$rankFusion` can report the same rank for documents with identical lexical scores (identical text from different labelers), which is expected. It reports `rank: "NA"` for inputs that didn't return a document; those are now omitted from "retrieved via".

- **Shopper-UX iteration on Atlas (`uv run scripts/atlas_smoke.py`, 25/27):**
  - Grouped keyword results: 6 products / 27 SKUs for "atorvastatin" in one round trip.
  - Single-box routing works: identifier ~110 ms, hybrid ~900 ms on first call (includes building the suggestion vocabulary), answer ~340 ms.
  - "bulk bottles" suggests *Package type = Bottle*.
  - Family page with in-stock alternatives works, and the reorder list is gated.
  - The two remaining failures are the known semantic misses above.

### Atlas best-practice review: inventory and promising (Dec 14 2026, MongoDB 9.0.9)

**Evidence (read-only, `explain` executionStats):**

| Query | Plan | Keys / docs / returned |
|---|---|---|
| Card badges: `inventory {sku: {$in: 24 SKUs}}` | `IXSCAN(sku_location)` → `FETCH` | 97 / 96 / 96, 0 ms |
| Buy box: `inventory {sku}` | `IXSCAN(sku_location)` → `FETCH` | 4 / 4 / 4 |
| Today's slots: `pickup_capacity {_id: {$in}}` | `IXSCAN(_id_)` | point lookups |

No collection scans; every document examined is returned. Reservations are single-document conditional updates, or one transaction when a pickup slot is involved.

**Fixed in this review:**
- **Data lifecycle:** `pickup_capacity` had no expiry (one document per store per day, forever). It now has an `expiresAt` date (two days after the store-local day ends) and a **TTL index**, so past days delete themselves.
- **Validation:** `pickup_capacity` had no validator. It now requires its fields and enforces `used ≤ limit` with `$expr`, even if application code is wrong (verified on Atlas: an over-capacity document is rejected, code 121).
- **Transactions:** the stock + slot transaction now states its guarantees: `readConcern: snapshot`, `writeConcern: majority`, primary reads, bounded by the client operation timeout (`timeoutMS`), instead of relying on driver/cluster defaults.
- **Safe defaults:** the simulation write endpoints are now **off by default with `AUTH_MODE=oidc`** (real identities); opt in with `INVENTORY_SIMULATION=on`. Demo personas keep them on.
- **Schema versioning:** `inventory` and `pickup_capacity` documents carry `schemaVersion`, like every other collection.
- **Connections:** the inventory writer reuses the app's connection pool when it's the same user (no second pool, no second DNS/SRV lookup) and otherwise connects at startup, so failures surface before the first click.

**Recommended next (not implemented):**
1. **Least-privilege users for Northwind.** The demo currently runs as the single `MONGODB_URI` user because the three role-scoped users can't read `catalog_demo_northwind_outdoor`. Grant the roles in `docs/SECURITY_AND_OPERATIONS.md` (including `inventory` / `pickup_capacity`) so the price boundary is enforced by the database again.
2. ~~**Keep the availability summary in sync with a change stream**~~ **Done (Dec 14):** change stream on `inventory`, resume tokens, startup reconciliation, gap-free start, dedicated stream client. See the ATP section.
3. ~~**Reservation expiry**~~ **Done (Dec 14):** `reservations` with TTL + pre-images, change-stream release, idempotent via `reservation_releases`. Found while testing: change streams must not share the API client's `timeoutMS` (5 s), or the cursor is killed and reopened constantly and events can be missed.
4. **Connection string:** use the standard (non-SRV) connection string or a reliable resolver for live demos. Most startup delays and the hung first write were local DNS failures resolving the `mongodb+srv` record.
5. **Search performance at scale:** `storedSource` for the card fields on `product_families` (lets `$search` return results without a fetch from the database), and **Search Nodes** to isolate search and vector workloads from writes, when the catalog grows to the full 15,000 SKUs.
6. **Operations:** enable Query Profiler and Performance Advisor alerts on the cluster, `$indexStats` reviews for unused indexes, backup with point-in-time restore, and alerts on transaction aborts and write conflicts for `inventory`.

### MongoDB assessment and fixes (Nov 16 2026, read-only evidence from Atlas: `$collStats`, `$indexStats`, `explain`, 5× timed runs)
- **Every query path uses an index.** Identifier `$or` (1 key / 1 doc), SAP sync (EXPRESS_IXSCAN), reorder `_id $in`, offers `{accountId, sku}`, category counts (covered, 0 docs examined). No collection scans, no unused indexes.
- **Changes made:**
  - **Faster descriptive search:** the query embedding now starts in parallel with facet and attribute detection, and unfiltered facets are cached (5 min).
  - **Family page in one round trip:** `familyPipeline()` uses `$match` + `$lookup` into offers, and the `$lookup` uses the `account_sku` index with no collection scan. The `$lookup` is **only added for entitled accounts** (tested).
  - **No in-memory sort on the family page:** `{productId: 1, _id: 1}` replaces `{productId: 1}`.
  - **Connection settings:** `minPoolSize: 2` and `zlib` compression, both configurable, with the reasoning in comments.
  - **Query timeout:** every app query has a 5 s operation timeout (`timeoutMS`, sent to the server as `maxTimeMS`; `MONGODB_TIMEOUT_MS`, `0` disables it). A timed-out request returns HTTP 504.
  - **Schema versioning:** `schemaVersion` (int) is required on `products`, `offers` and `account_lists`.
  - **Bounded account lists:** `account_lists` has a validator, and its `items` array is capped with `maxItems`. Verified on Atlas: a 60-item list is rejected.
  - **Browse sort by title:** browse now sorts by the token-indexed `title` that cards display.
- **Latency, medians from a remote laptop (108 ms round trip):**

  | Path | Before | After |
  |---|---|---|
  | Descriptive Smart search | 602 ms | **380 ms** |
  | Family page (buyer) | 227 ms | **111 ms** |
  | Keyword search | 161 ms | **121 ms** |
  | `$rankFusion` | 260 ms | **189 ms** |

  Most of what remains is network distance plus the Voyage call (~177 ms). Running the app in the cluster's region is the next big win.
- **Least-privilege users and blue/green indexes, done:** see `docs/SECURITY_AND_OPERATIONS.md`.
  - **Users:** `catalog_public_app` gets *Unauthorized* on offers, `catalog_account_app` is used only for entitled personas, and `catalog_writer` handles scripts.
  - **Indexes:** versioned, content-addressed index names behind a pointer. A rollback and roll-forward rehearsal under live queries gave 0 errors.
  - `atlas:smoke` passes **29/29**.
- **Still open (your call):** running the app in the cluster's region; a dedicated cluster with Search Nodes; re-measuring at 15,000 SKUs.

### Limitations — read before presenting
- Atlas mode has been validated end to end on one cluster (see above). RAG generation with a real LLM (OpenAI `gpt-6.1-terra` via the AI gateway) has been exercised on Northwind, and its answers cited only retrieved SKUs, but it has **not** been systematically evaluated.
- If the LLM call fails, `/api/ask` (and a question in Smart search) returns an error; there is no fallback to the template answer. The reranker, by contrast, falls back to first-stage order.
- The simulated embedder depends partly on profile `semanticHints`. Without them, Masters scores drop to hit@1 6/7 and P@5 0.80. Its results show that the retrieval *pipeline* works; they do not measure semantic quality. Real-model quality must be measured with Voyage on Atlas.
- The mock lexical scorer approximates BM25, phrase, prefix, synonyms and 1-edit fuzzy matching. Atlas scores and orderings will differ.
- Facet counts use standard (non drill-sideways) faceting: once you select a value, other values of that same facet disappear.
- The evaluation set is small and synthetic. A 700- or 15,000-SKU synthetic seed **does not prove production performance or relevance**.
- Persona switching (`AUTH_MODE=demo`, the default) is a demo header, **not authentication**. `AUTH_MODE=oidc` verifies bearer tokens, but it has only been tested with locally signed test tokens, not a real identity provider, and the UI has no sign-in flow. The claim names (`account_id`, `license_status`) are placeholders.
- **To verify on first Atlas run:** that `$rankFusion` returns `scoreDetails.details[].inputPipelineName/rank` as used for the "retrieved via" labels (the results don't depend on it); that `binData` vectors index correctly with your driver version (PyMongo ≥ 4.10); and that `$search` `sort` (browse mode, no query) is accepted together with the `facet` collector on your cluster version. If it isn't, drop `sort` for browse or sort with `$sort` inside the `docs` branch.
- SAP integration is simulated: the `ZZ_*` field names are assumptions, and no SAP connection exists.
- After a fresh `seed.py`, run `create_indexes.py`: seeding doesn't create or activate the search indexes, and without an active pointer, browse can fail with `No document returned from $SetVariableFromSubPipeline`.

## Production considerations — decisions to validate with the retailer

1. **Upstream sync:** systems of record (ERP, PIM, pricing, accounts) and their update latency. Batch vs CDC (Kafka/Debezium, Atlas Stream Processing) into `products` and `offers` projections. Conflict and ownership rules per field. Atlas does not sync these systems automatically.
2. **Identity and entitlement:** how license verification (state and DEA status, where relevant) maps to roles. Token verification, claim → role mapping and an audit line per price access are implemented (`AUTH_MODE=oidc`); still to decide: the identity provider, the real claim names, the browser sign-in flow, where audit lines are stored, and whether to add separate API scopes or field-level encryption.
3. **Pricing and inventory rules:** contract tiers, GPO pricing, price effective dates, allocation, the meaning of each quantity band, and whether "availability" may be shown before checkout. The demo's prices are random synthetic values.
4. **Regulated attributes:** the authoritative sources for NDC, schedules, storage, and hazardous classifications. Exact identifiers and these attributes must never be inferred from vectors. Keep the clinical-intent guardrail and get compliance review of all copy.
5. **Embeddings:** model choice and dimensions, cost, refresh on content change, re-embedding on model upgrades, multilingual needs, and app-side embedding vs Atlas Automated Embedding (GA, supported here with `EMBEDDING_MODE=atlas`).
6. **Relevance:** tune synonyms and boosts with real search logs. Consider hybrid fusion (`$rankFusion`) if the cluster version supports it. Add an offline evaluation set and A/B tests.
7. **Scale and operations:** dedicated Search Nodes, index sizing for the full catalog with vectors (quantization), `numCandidates` tuning, query latency SLOs, backup, alerting, and environment separation.
8. **Out of scope here:** payment, invoicing, EDI (850/855/856/810), returns, and clinical decision support. The demo's checkout only turns held units into a sale and writes an order document.
