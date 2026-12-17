# Presenter Script (≈6 minutes) — Masters Pharmaceutical profile

> **Shopper-first flow (recommended).** Keep **Presenter mode off** for beats 1–5 so the audience sees a storefront. Turn it on for the "under the hood" beat.
> 1. *One box:* type `atorvastatin`. You get one card per product with "6 options · 5 manufacturers". Open it, switch pack size and manufacturer, and open *All options*.
> 2. Type `large bulk bottles for high-volume counting`. Click the **Narrow down → Package type: Bottle** chip. "The box understood a description, and the suggestions turn words into exact filters."
> 3. Type `4100001` (SAP number without zeros). It jumps straight to the item.
> 4. Ask `Do you carry atorvastatin in bulk bottles, and in what counts?`. You get an answer with SKU citations.
> 5. Switch to **Riverbend**: prices, delivery dates from the distribution centres, the **Reorder list** in the header, *In stock in other options*, and **Add to order** (it holds stock; **Submit order** sells it).
> 6. Turn **Presenter mode on**: routing label, ENN/ANN plan, timings, technical tabs, Under the hood.
>
> The detailed beats below still apply in Presenter mode.

## How to use this script

Every beat follows the same pattern:
- **Problem:** the business need, in the buyer's words.
- **Show:** the clicks.
- **Explain:** plain language first; the → *Tech* line is for developers and architects.
- **Takeaway:** one sentence to say and pause on.

**Teaching aids in the app** (Presenter mode on, **Explain** ticked):
- A **Lesson** card on each tab: the problem, how it works, example queries with *what to notice*, and the MongoDB features.
- A **What just happened** panel under every result: route → searches → merge/rerank → what this persona may see. It's built from the real response.
- Dotted-underlined terms show a definition on hover; **Glossary** lists them all.
- One-line captions in **Under the hood**.

For a pure storefront look, leave Presenter mode off (beats 1–5 of the shopper-first flow), or untick **Explain**.

**Setup:** from the repository root, run `PROFILE=masters-pharma uv run python -m catalog_demo.server` (or `PROFILE=masters-pharma DATA_MODE=atlas uv run python -m catalog_demo.server`; Northwind is the default profile, so set `PROFILE`; if your `.env` sets `MONGODB_DB`, point it at the Masters database for this run, e.g. `MONGODB_DB=catalog_demo_masters_pharma`). Open http://localhost:3000. Check the badges under the header. **Green** means it is running on Atlas. **Amber** means it is simulated. Say which one the audience is seeing. Never call amber results "Atlas Vector Search".

---

## 1. Public browsing (0:00–0:50)

- **Problem:** "One trustworthy catalog for 15,000+ items, and each product type has different attributes."
- **Show:** persona **Public visitor**. Click through **Generic Drugs → Vaccines → Ancillary Supplies**. Point to the grey banner and the 🔒 line on each card.
- **Explain:**
  - "Seven categories, each with its own attributes. Drugs have dosage form and strength. Vaccines have presentation and storage temperature. Supplies have supply type and gauge."
  - "They all live in a single `products` collection, and each document keeps its own `attributes` subdocument. No table per category, no migration when a new attribute appears."
  - "Wholesale price and SKU-level availability are **not in this response at all**. The server never sends them to an anonymous visitor."
  - → *Tech:* document model with a `$jsonSchema` validator (`oneOf` per category); an aggregation `$group` builds the category counts.
- **Takeaway:** "Flexible where products differ, strict where it matters."

## 2. Keyword search + facets (0:50–1:50)

- **Problem:** "Buyers find items fast using their own vocabulary: abbreviations, partial names, typos."
- **Show:** type `ator` and pause to show the **autocomplete**. Then search `unit dose`. Click **Generic Drugs**. Pick **Package type = Unit-dose blister** and **Dosage form = Capsule**.
- **Explain:**
  - "This is Atlas Search. A match in the name counts more than in the ingredient, brand or description. An exact phrase gets a bonus, typos are tolerated, and a synonym map means `ud` also finds unit-dose items."
  - "The sidebar now shows *Dosage form, Strength, Package type*: the filters come from the selected category."
  - "Filters decide *which* products appear. Relevance only decides the *order*."
  - → *Tech:* weighted fields (name > ingredient > brand > description), `phrase` boost, `fuzzy`, synonyms from a collection. `compound.filter` with `equals` on `token` fields; the `facet` collector returns results, facet counts and the total in **one** query.
- **Takeaway:** "Fast, forgiving, and every result is explainable."

## 3. Semantic discovery with Vector Search (1:50–3:20)

- **Problem:** "Shoppers describe what they need without knowing catalog terms."
- **Show:** switch to **Describe it**. Click the chip *"single doses sealed separately for long-term care medication carts"*. Point to **Why it matched**. Choose category **OTC** and run it again. Optional: type *"what treats a headache"*.
- **Explain:**
  - "Each product's public text (name, attributes, packaging, handling) was turned into a vector: numbers that capture its meaning. The query is turned into a vector the same way, and Atlas finds the closest products."
  - "No product says 'medication cart', but the results are individually sealed unit-dose items."
  - "**Why it matched** shows the similarity score, shared terms and evidence from the catalog content (package description, flags). Similarity is a *discovery signal*. The amber note says it plainly: it does **not** establish equivalence, substitutability or clinical suitability."
  - "Structured pre-filters stay applied inside the vector search. Facets that aren't indexed as vector filters are greyed out so it's clear they aren't applied."
  - "*What treats a headache* is refused: Masters' profile blocks clinical intent."
  - → *Tech:* `$vectorSearch` (first stage) with an MQL pre-filter on indexed `filter` fields. A planner picks exact (ENN) search when the filter keeps < 5% of the catalog (e.g. Vaccines), otherwise ANN with 20× or 40× candidates. **What just happened** shows which, and why.
- **Takeaway:** "Meaning-based discovery, with guardrails the retailer controls."

## 4. Exact SKU lookup (3:20–3:50)

- **Problem:** "Reorders by item number must be deterministic."
- **Show:** **Atlas Search** tab → `MP-100001`, then `MP-999999`. Then the product's **NDC**, e.g. `99650-0001-08` and the same digits without dashes `99650000108`: both find Atorvastatin 10 mg. "Pharmacists order and reconcile by NDC (fictional here: the 99 labeler prefix marks them synthetic)."
- **Explain:** "When the input matches the SKU, SAP or NDC pattern, the app skips relevance ranking and runs an indexed equality lookup. You get exactly one result or none. `MP-999999` returns nothing; it doesn't guess. Typing a SKU into *Describe it* also goes to exact lookup."
  - → *Tech:* `_id` is the SKU, so the built-in `_id` index serves it; `explain` shows 1 key / 1 document examined.
- **Takeaway:** "Not everything should be 'smart': identifiers are exact."

## 5. Licensed buyer context (3:50–4:40)

- **Problem:** "Buyer-specific pricing and availability, safely gated."
- **Show:** persona **Harbor Lane (pending verification)**: still locked, no stock or delivery dates either. Switch to **Riverbend Community Pharmacy**: cards show *Your wholesale price* and **🚚 Arrives Thu Dec 17** from the nearest distribution centre with stock. Open a product: the buy box adds *As of*, the delivery promise and **Add to order**; *All options* shows each pack's availability. Switch to **Summit LTC**: the same SKU shows a different (synthetic) price.
- **Explain:**
  - "Harbor Lane is registered but not verified, so it has no entitlement."
  - "Prices live in a separate `offers` collection keyed by account + SKU, a projection from the pricing engine. Stock lives in `inventory`, one document per distribution centre and SKU. The server reads them only for roles the profile marks as entitled."
  - "The persona switcher is a demo control, not authentication."
  - → *Tech:* separate collection because the owner, update rate and access boundary differ. Unique index `{accountId, sku}`; in Atlas mode, separate least-privilege database users so the boundary is enforced by the database. **What just happened** → last step names the role and what was (or wasn't) joined.
- **Takeaway:** "Restricted data isn't hidden in the browser: it's never sent."

### 5b. Place an order (optional, +1:30)

- **Problem:** "A buyer reorders 12 boxes. The stock must be theirs from the moment they add it, and only leave the shelf when they submit."
- **Show:**
  1. As **Riverbend**, open *Atorvastatin calcium 10 mg*. The buy box: the price and **$0.08 / tablet · 100 per pack** (open *All options* to compare per-tablet prices across packs), and *Delivery — arrives Thu–Fri* from the **Columbus DC** (1–2 days, cut-off 17:00 ET) or Reno (2–3 days).
  2. Qty 12 (all of Columbus's stock on a fresh seed), **Add to order**. In the ATP table (presenter): Columbus *Reserved* +12, ATP 0, a hold that expires in 30 minutes. The buy box now promises the slower Reno DC: "the next order would come from there."
  3. **Reorder list** → **Add** on two lines: each adds the last ordered quantity. Then **⚡ Quick order**: paste NDCs with quantities (one per line, e.g. from a spreadsheet), including one unknown NDC and one too-large quantity → three lines held, the other two listed with the reason. "Identifiers resolved by exact lookups, availability for every line in one query, each line held in its own transaction."
  4. Header **Order (n)**: lines, holds counting down, totals at Riverbend's prices. Switch to **Summit**: an empty order, because carts are per account. Switch back.
  5. **Submit order**: order number, lines, promise per line. Columbus *On hand* −12, *Reserved* back.
- **Explain:** "Adding holds the stock in one transaction; submitting turns held units into a sale and writes the order in another. If a hold expired in between, the whole order is refused and nothing changes. Public visitors and Harbor Lane don't even see stock levels: availability is restricted data here."
  - → *Tech:* `fulfillment.requiresAccount: true` gates `/api/availability` and the card dates; `carts` (bounded, TTL 72 h) and `orders` are validated collections; checkout is one multi-document transaction across `reservations`, `inventory`, `reservation_releases`, `orders` and `carts`.
- **Takeaway:** "The same catalog, the same stock rules, from search to a submitted order."

### 5c. Stock you can promise (optional, +1:30, presenter mode)

- **Problem:** "Two pharmacies order the last cases at the same time. The DC must never promise the same unit twice, and an abandoned order must give its stock back."
- **Show** (as **Riverbend**, on any product page, **ATP by location**):
  1. **Read it** (the line explains the DC with the most stock): "On hand minus reserved minus safety stock = available to promise. Columbus delivers in 1–2 days, Reno in 2–3; orders are filled from whichever can deliver first." Open **All options**: every pack's availability and *In stock in other options* come from the same numbers.
  2. **Race** at Columbus: two orders for every remaining unit at the same moment. One wins, one gets *another order got there first*.
  3. **Phone/EDI order** at Columbus after ATP hits 0: it still goes through, because an order from another channel may use safety stock; an online reservation can't.
  4. **Expire holds now**, then **Refresh** after about a minute: the TTL index deleted the hold and the change stream gave the units back.
  5. **Race** at Reno too, so both DCs are at 0: the buy box says *Not available for delivery*, **Add to order** turns into *Out of stock*, and the product disappears from *In stock in other options* on its sibling packs. "The change stream rewrote the product's summary as soon as the last DC crossed zero."
  6. **Reset this SKU**.
- **Explain:** "One conditional update per reservation, no locks. Holds expire by themselves. And none of this is visible to the public visitor or to Harbor Lane: stock levels are restricted data for Masters."
  - → *Tech:* `inventory` (one document per DC × SKU, validator rejects negatives), `findOneAndUpdate({atp: {$gte: qty}})`, `reservations` with TTL + change-stream pre-images, `fulfillment.requiresAccount` gating `/api/availability`, `/api/delivery` and list stock.
- **Takeaway:** "The promise on the screen is the stock in the database, for every channel."

## 6. Category-specific detail page (4:40–5:20)

- **Problem:** "Each product type needs its own detail page, from one data model."
- **Show:** open a **Specialty Drugs** item (search `Zentrova`), then an **Ancillary Supplies** item. Compare the common fields table with the category attribute tables.
- **Explain:** storage temperature and distribution on the specialty item; supply type, gauge and pack size on the supply item. Show the **Restricted fields** table with its explanations and the **Provenance** line (ERP item master, PIM, pricing).
- **Takeaway:** "One collection, category-specific experiences."

### 6b. SAP as the source (optional, +40 s)

- **Problem:** "SAP stays the system of record; Atlas replaces the Cosmos + Elasticsearch hop."
- **Show:** open any product's detail page and point to **SAP material #** and the provenance line (material, type, plant, sales org, synced). Search `4100001` (no leading zeros) to show an exact lookup. In a terminal, run `PROFILE=masters-pharma uv run scripts/sap_sync.py`: an update that triggers re-embedding, an insert, a discontinue from the deletion flag, and a rejected record with a validation error.
- **Explain:** "Only changed content is re-embedded, and the search indexes follow the collection automatically."
- **Takeaway:** "One database instead of a database plus a search engine to keep in sync."

### 6c. Ask (RAG) (optional, +45 s)

- **Problem:** "Some buyers ask a question rather than search."
- **Show:** Ask tab → *"Do you carry atorvastatin in bulk bottles, and in what counts?"* Then switch to a buyer persona.
- **Explain:**
  - "The answer comes with clickable SKU citations, and each card says it was 'retrieved via vector + keyword'. Keyword retrieval makes sure exact names and counts are found; vectors cover descriptive wording."
  - "Point out the amber badge if no LLM is configured."
  - "Prices appear on the cards, but prices are never sent to the model. The prompt is under *Under the hood → Last query*."
  - → *Tech:* `$rankFusion` (reciprocal rank fusion of `$vectorSearch` and `$search`), then a grounded prompt; citations not in the retrieved set are flagged.
- **Takeaway:** "Answers only from catalog content, with sources you can check."

## 7. Under the hood (5:20–6:10)

- **Problem:** "Is this real?"
- **Show:** click **Show document, indexes & query**. Tabs: *Product document* (core fields, `attributes`, `sources`, truncated `embedding` plus `embeddingMeta`), *Embedding input text*, *Atlas Search index* (string + autocomplete + token mappings, synonyms), *Vector Search index* (vector + filter fields), *Schema validator* (`oneOf` per category), and *Last query* (the exact `$search` / `$vectorSearch` pipeline). Each tab has a one-line caption.
- **Explain:** "Every one of these definitions is generated from the retailer profile. The same app runs `PROFILE=northwind-outdoor` for an outdoor retailer." For a Voyage AI–focused version of the demo on that profile, see `docs/DEMO_SCRIPT_NORTHWIND_VOYAGE.md`.
- **Takeaway:** "Standard MongoDB queries and indexes, nothing hidden."

## 8. Close: demo vs production (6:10–6:40)

- "What's real here: the data model, the index and query patterns, and the server-side shaping."
- "What still needs a customer-specific design: syncing from ERP, PIM, and pricing (for example, change streams or CDC into projections); identity and license verification; pricing and inventory rules; embedding refresh and model choice; payment, invoicing and EDI; operational SLOs, security reviews, and relevance tuning with real queries."
