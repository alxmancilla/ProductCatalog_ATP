# Presenter Script (≈6 minutes) — Masters Pharmaceutical profile

> **Shopper-first flow (recommended).** Keep **Presenter mode off** for beats 1–5 so the audience sees a storefront. Turn it on for the "under the hood" beat.
> 1. *One box:* type `atorvastatin`. You get one card per product with "6 options · 5 manufacturers". Open it, switch pack size and manufacturer, and open *All options*.
> 2. Type `large bulk bottles for high-volume counting`. Click the **Narrow down → Package type: Bottle** chip. "The box understood a description, and the suggestions turn words into exact filters."
> 3. Type `4100001` (SAP number without zeros). It jumps straight to the item.
> 4. Ask `Do you carry atorvastatin in bulk bottles, and in what counts?`. You get an answer with SKU citations.
> 5. Switch to **Riverbend**: prices and availability, the **Reorder list** in the header, the disabled *Add to order* with its explanation, and *In stock in other options*.
> 6. Turn **Presenter mode on**: routing label, ENN/ANN plan, timings, technical tabs, Under the hood.
>
> The detailed beats below still apply in Presenter mode.

**Setup:** from the repository root, run `uv run python -m catalog_demo.server` (or `DATA_MODE=atlas uv run python -m catalog_demo.server`). Open http://localhost:3000. Check the badges under the header. **Green** means it is running on Atlas. **Amber** means it is simulated. Say which one the audience is seeing. Never call amber results "Atlas Vector Search".

---

**1. Public browsing (0:00–0:50)** — *Business need: one trustworthy catalog for 15,000+ items.*
- Persona: **Public visitor**. Click through **Generic Drugs → Vaccines → Ancillary Supplies**.
- Say: "Seven categories, each with its own attributes. Drugs have dosage form and strength. Vaccines have presentation and storage temperature. Supplies have supply type and gauge. They all live in a single `products` collection, and each document keeps its own `attributes` subdocument."
- Point to the grey banner and the 🔒 line on each card: "Wholesale price and SKU-level availability are **not in this response at all**. The server never sends them to an anonymous visitor." (*Atlas: document model; aggregation `$group` builds the category counts.*)

**2. Keyword search + facets (0:50–1:50)** — *Business need: buyers find items fast using their own vocabulary.*
- Type `ator` and pause to show the **autocomplete**. Then search `unit dose`.
- Say: "This is Atlas Search. It uses weighted fields (name > ingredient > brand > description), a phrase boost, fuzzy matching for typos, and a synonym map, so `ud` also finds unit-dose items."
- Click **Generic Drugs**. The sidebar now shows *Dosage form, Strength, Package type*. Pick **Package type = Unit-dose blister** and **Dosage form = Capsule**. "These filters come from the selected category. They are exact `equals` filters on `token` fields, so they decide which products appear. Relevance only decides the order." (*Atlas Search `compound` with the `facet` collector: results, facet counts and total come back in **one** query.*)

**3. Semantic discovery with Vector Search (1:50–3:20)** — *Business need: shoppers describe what they need without knowing catalog terms.*
- Switch to **Describe it**. Click the chip *"single doses sealed separately for long-term care medication carts"*.
- Say: "The query text is embedded and sent to `$vectorSearch` against product embeddings. Those embeddings are built from public catalog content only: name, attributes, packaging, and handling. No product says 'medication cart', but the results are individually sealed unit-dose items."
- Point to **Why it matched**: the similarity score, shared terms, and evidence from the catalog content (package description, flags). "Similarity is a *discovery signal*. The amber note says it plainly: it does **not** establish equivalence, substitutability, or clinical suitability."
- Choose category **OTC** and run it again. "Structured pre-filters stay applied inside `$vectorSearch`. Facets that aren't indexed as vector filters are greyed out so it's clear they aren't applied."
- Optional: type *"what treats a headache"* to show the refusal. Masters' profile blocks clinical intent.

**4. Exact SKU lookup (3:20–3:50)** — *Business need: reorders by item number must be deterministic.*
- **Atlas Search** tab → `MP-100001`. "When the input matches the SKU pattern, the app skips relevance ranking and runs an indexed equality lookup. You get exactly one result or none. `MP-999999` returns nothing; it doesn't guess. Typing a SKU into *Describe it* also goes to exact lookup."

**5. Licensed buyer context (3:50–4:40)** — *Business need: buyer-specific pricing and availability, safely gated.*
- Switch persona to **Harbor Lane (pending verification)**. Still locked: "This account is registered but not verified, so it has no entitlement."
- Switch to **Riverbend Community Pharmacy**. Cards now show *Your wholesale price, Availability, Quantity band, As-of*. Switch to **Summit LTC**: the same SKU shows a different (synthetic) price.
- Say: "Prices and stock live in a separate `offers` collection keyed by account + SKU. It is a projection from the pricing engine and ERP. The server joins it only for roles the profile marks as entitled. The persona switcher is a demo control, not authentication."

**6. Category-specific detail page (4:40–5:20)**
- Open a **Specialty Drugs** item (search `Zentrova`), then an **Ancillary Supplies** item. Compare the common fields table with the category attribute tables. Point out storage temperature and distribution on the specialty item, and supply type, gauge, and pack size on the supply item. Show the **Restricted fields** table with its explanations and the **Provenance** line (ERP item master, PIM, pricing).

**6b. SAP as the source (optional, +40 s)**: *Business need: SAP stays the system of record; Atlas replaces the Cosmos + Elasticsearch hop.*
- Open any product's detail page and point to **SAP material #** and the provenance line (material, type, plant, sales org, synced). Search `4100001` (no leading zeros) to show an exact lookup.
- In a terminal, run `uv run scripts/sap_sync.py`: an update that triggers re-embedding, an insert, a discontinue from the deletion flag, and a rejected record with a validation error. "Only changed content is re-embedded, and the search indexes follow the collection automatically."

**6c. Ask (RAG) (optional, +45 s)**
- Ask tab → *"Do you carry atorvastatin in bulk bottles, and in what counts?"* Point out the answer with clickable SKU citations, and "retrieved via vector + keyword" on each card. "Keyword retrieval makes sure exact names and counts are found; vectors cover descriptive wording." Point out the amber badge if no LLM is configured.
- Switch to a buyer persona: prices appear on the cards, but "prices are never sent to the model". Show the prompt under *Under the hood → Last query*.

**7. Under the hood (5:20–6:10)**
- Click **Show document, indexes & query**. Tabs: *Product document* (core fields, `attributes`, `sources`, truncated `embedding` plus `embeddingMeta`), *Embedding input text*, *Atlas Search index* (string + autocomplete + token mappings, synonyms), *Vector Search index* (vector + filter fields), *Schema validator* (`oneOf` per category), and *Last query* (the exact `$search` / `$vectorSearch` pipeline).
- "Every one of these definitions is generated from the retailer profile. The same app runs `PROFILE=northwind-outdoor` for an outdoor retailer." For a Voyage AI–focused version of the demo on that profile, see `docs/DEMO_SCRIPT_NORTHWIND_VOYAGE.md`.

**8. Close: demo vs production (6:10–6:40)**
- "What's real here: the data model, the index and query patterns, and the server-side shaping. What still needs a customer-specific design: syncing from ERP, PIM, and pricing (for example, change streams or CDC into projections); identity and license verification; pricing and inventory rules; embedding refresh and model choice; ordering and EDI; operational SLOs, security reviews, and relevance tuning with real queries."
