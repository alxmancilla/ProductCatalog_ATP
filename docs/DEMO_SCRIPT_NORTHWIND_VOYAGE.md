# Presenter Script (≈12 minutes): Northwind Trail Supply on MongoDB Atlas

> **Story:** one outdoor catalog on Atlas, and everything a shopper needs before checkout.
> 1. **Find it**: Atlas Search for exact words, typos and SKUs; Vector Search with **Voyage AI** embeddings for intent; the **Voyage AI reranker** for precision; **Automated Embedding** created live.
> 2. **Ask about it**: grounded answers with SKU citations (RAG with Claude).
> 3. **Get it**: **available to promise**: pickup today, delivery dates with cut-offs, store pickup capacity, and no overselling.
>
> Short on time (≈6 min)? Do beats 1, 2, 3, 4 and 7, and skip 5, 6 and 8.

## Setup (do this 15 minutes before)

- **Data and indexes** (once, Atlas):
  ```bash
  PROFILE=northwind-outdoor uv run scripts/seed.py
  PROFILE=northwind-outdoor EMBEDDING_MODE=app uv run scripts/create_indexes.py   # app-embedded first, so beat 5 has something to switch from
  ```
  To build the `autoEmbed` index live in beat 5, it must not exist yet. If you ran beat 5 in a rehearsal, remove it with `PROFILE=northwind-outdoor EMBEDDING_MODE=app uv run scripts/create_indexes.py --prune`.
- **Start the server.** Until the least-privilege users can read the Northwind database, run everything as the single `MONGODB_URI` user:
  ```bash
  PROFILE=northwind-outdoor DATA_MODE=atlas MONGODB_URI_PUBLIC= MONGODB_URI_ACCOUNT= MONGODB_URI_WRITER= uv run python -m catalog_demo.server
  ```
  Startup takes 30–60 s. If it hangs, it's usually DNS (`All nameservers failed…`): switch the laptop to a public DNS resolver such as 1.1.1.1.
- **RAG:** `.env` has `LLM_GATEWAY_URL` (the AI gateway), `AI_GATEWAY_API_KEY`, and either Claude (`LLM_PROVIDER=anthropic`, `LLM_MODEL=claude-opus-5-5`) or OpenAI (`LLM_PROVIDER=openai`, `LLM_MODEL=gpt-6.1-terra`, `LLM_REASONING_EFFORT=low`). Switching is just those lines plus a restart. The startup banner must say `rag: RAG · Anthropic … via gateway` or `OpenAI … via gateway`, not "SIMULATED".
- **Browser:** open http://localhost:3000 and turn on **Presenter mode**. Check the badges: **green** = live on Atlas, **amber** = simulated; say which one the audience sees.
- **Clean state:** on any product page in presenter mode, **Reset this SKU** puts that SKU's stock back and clears **all of today's pickup slots**. Do it once before you start.
- **Mock fallback** (no cluster): `PROFILE=northwind-outdoor DATA_MODE=mock EMBEDDING_MODE=app uv run python -m catalog_demo.server`. With `VOYAGE_API_KEY` set, embeddings and reranking are still real Voyage calls. Skip beat 5; ATP runs in memory.

---

## 1. Atlas Search: exact words, typos, synonyms (≈1.5 min)

- Tab **Atlas Search (lexical · SKU)**. Search `headlamp`, then `hedlamp` and `headlmap`: same headlamps. "One-character typos are tolerated (`fuzzy`, `maxEdits: 1`; the first letter must match) and rank below exact hits." `tnet` finds tents too.
- Chips `sleping bag` and `titanium pot`, then type `head torch` and `puffy`. "Synonyms live in a collection the merchandiser owns: head torch = headlamp, puffy = down jacket."
- Type `hedl` and pause for the **autocomplete** (also typo-tolerant). Search `NW-100001`: exact SKU lookup, about 80 ms, no relevance guessing.
- Pick **Headlamps**, then a **Brightness** facet. "Results, facet counts and the total come back in one `$search` query."

## 2. Where keywords fall short (≈1 min)

- Still on Atlas Search: `safe drinking water from a stream`, `see the trail before sunrise`, `stay warm on a freezing night in the mountains`.
- Results: a water sandal, a trail runner, a headlamp. "Keyword search matched *water*, *trail* and *night*. It doesn't know the shopper needs a filter, a headlamp or a sleeping bag."

## 3. Vector Search with Voyage AI embeddings (≈1.5 min)

- Tab **Describe it (Vector Search)**, same three queries: a squeeze filter, a headlamp, a sleeping bag.
- "Every product's public text was embedded with Voyage AI `voyage-4-large` (1024 dimensions). The query is embedded the same way and `$vectorSearch` finds the closest products. No product says *before sunrise*; the headlamp copy says *pre-dawn alpine starts*."
- `make my morning coffee at camp` finds a canister stove.
- Category **Footwear** + `something to keep my feet dry on rainy hikes`: "Structured pre-filters run inside `$vectorSearch`." Stock and prices are never embedded.

## 4. The Voyage AI reranker (≈1.5 min)

- Tab **Voyage AI (embed + rerank)**. Walk the three cards: **embedding model**, **vector index** (`vector`: the app stores the vectors), **reranker** (`rerank-3`, rescoring 3× the results shown, called through MongoDB's Voyage AI endpoint).
- Run `lightweight tent for backpacking`. The **1-person** Featherline UL moves from #3 to #1: "For one backpacker, *lightweight* means the smallest tent. A cross-encoder reads the query and each product together; cosine similarity doesn't."
- "Left: one `$vectorSearch` in similarity order. Right: the same candidates after the reranker. ▲/▼ show what moved." On Atlas: about 0.45 s for vector search plus 0.3 s for reranking.
- If asked: the reranker isn't always "more right". `shoes for crossing rivers` puts waterproof boots (*creek crossings*) above water sandals. That's why reranking is a per-surface switch, evaluated on real queries (`scripts/eval_semantic.py`).
- Expand **Vector index definition**: `type: "vector"` on `embedding`, plus `filter` fields, including `availability.pickupStores` (used in beat 7).

## 5. Live: Automated Embedding index (≈2 min, Atlas only)

- In a terminal:
  ```bash
  PROFILE=northwind-outdoor MONGODB_URI_WRITER= uv run scripts/demo_autoembed.py
  ```
  1. Current indexes and the blue/green pointer.
  2. The `autoEmbed` definition: `{"type": "autoEmbed", "modality": "text", "path": "embeddingText", "model": "voyage-4-large", …}`. "No vectors in our documents and no embedding code in our app. Atlas calls Voyage AI itself, on every insert and update."
  3. Create → READY (about a minute) → cut over. "The live index served queries the whole time."
- Refresh the **Voyage AI** tab: the index card says **autoEmbed** and "Embedded by: MongoDB Atlas". Rerun the query. "The app now sends query *text*; Atlas embeds it with the index's model. Vector search went from about 465 ms to 240 ms in our test, because there's no separate embedding call."
- After the show: `PROFILE=northwind-outdoor MONGODB_URI_WRITER= uv run scripts/demo_autoembed.py --back`.

## 6. Ask: grounded answers (≈1 min)

- Tab **Ask (RAG)**: *How can I get clean drinking water on the trail?* The badge names the model: **Anthropic claude-opus-5-5 via gateway** or **OpenAI gpt-6.1-terra via gateway**.
- The answer cites **SKUs** you can click (filters, purifiers). "Hybrid retrieval (keyword + vector, fused in one `$rankFusion` query), Voyage reranking, then the LLM writes only from those excerpts. A citation to anything not retrieved is flagged." About 0.6 s retrieval plus 2.5–5 s generation.
- "The model is swappable: same retrieval, same guardrails, Claude or OpenAI through one gateway setting."
- Switch to the member persona: prices appear on the cards, "but prices and stock are never sent to the model."

## 7. Available to promise: "In stock" isn't a promise (≈3.5 min)

*Persona **Alex (loyalty member)**, home store Boulder.*

- **On the cards.** Search `tent`. Each card shows **🚚 Arrives Wed Dec 16** and, where it applies, **📍 Pickup today at Boulder**. "Delivery dates depend on the clock, so they're computed for the cards on screen with one indexed query (about 200 ms), never stored in the search index."
- **Filter by pickup.** Click **📍 Pickup today at Boulder**. "Only products Boulder can promise today. It's an ordinary Atlas Search filter on a small summary field, and the same field works as a `$vectorSearch` pre-filter." Try `sleeping bag` with the filter on.
- **The promise.** Open a product. The buy box says *Pickup today at Boulder — 2 available · order within 5 h 26 min* and *Ship to home — arrives Wed Dec 16–Fri Dec 18 · order within 1 h 26 min*. "Cut-off times are store-local: order after 15:00 and the ship date moves a business day; after 18:00, pickup becomes tomorrow." Switch to **Guest**: stock bands only (In stock / Low stock), no counts. Switch back to Alex.
- **The math.** Presenter mode → **ATP by location**: "On hand minus reserved minus safety stock. Fort Collins has units on the shelf but isn't selling online yet, so it promises nothing. The **Slots** column is today's pickup capacity."
- **A store sale.** Click **POS sale** at Boulder: ATP drops. "A walk-in sale can use safety stock; online orders can't. The note says no search re-indexing was needed: only the inventory document changed."
- **No overselling.** Click **Race** at Denver: two shoppers ask for every remaining unit at the same moment. One wins, one gets *another order got there first*. "One conditional update, `atp >= qty`. No locks, no separate inventory service."
- **Search follows stock, asynchronously.** Denver hit zero. Click **Refresh** under the table: the search summary no longer lists Denver. "The request only wrote the inventory. A **change stream** on `inventory` noticed a store crossed zero and rewrote the product's search summary, under a second later. Writes from a real POS or OMS would be picked up the same way."
- **Holds expire by themselves.** The **Holds** box shows Denver's hold, expiring in 15 minutes. Click **Expire holds now**. "Atlas's **TTL index** deletes expired holds (its monitor runs about once a minute). A second change stream sees the deleted hold, thanks to **pre-images**, and gives the units and the pickup slot back, exactly once, even if the event were delivered twice." After about a minute, **Refresh**: Denver's ATP is back and Denver is back in the search summary.
- **Pickup capacity.** "Boulder can prepare 3 pickup orders a day." Click **Reserve 1** at Boulder on three different products (open each from the pickup-filtered list); the Slots column goes 1/3, 2/3, 3/3. On a fourth product: *Could not reserve 1 at Boulder: today's pickup slots are full*, and its buy box and card switch to **Pickup tomorrow at Boulder**. "The stock and the pickup slot are taken in one multi-document transaction: both or neither. The refused order didn't touch that product's stock."
- **Reset this SKU** (clears today's slots too).

## 8. Under the hood (optional, ≈1 min)

- **Under the hood** → *Product document* (`availability.pickupStores`, `embeddingText`), *Atlas Search index*, *Vector Search index* (`availability.pickupStores` filter), *Last query* (the exact `$search` / `$vectorSearch` / `$rankFusion` pipeline).
- "Collections: `products` and `product_families` for discovery, `inventory` (one document per store × SKU, with a validator that rejects negative stock), `pickup_capacity` (one document per store per day, TTL), `reservations` (holds, TTL + change-stream pre-images), `reservation_releases` (makes releases idempotent), `offers` for member prices. Every definition is generated from the retailer profile."
- `GET /api/status` → `changeStreamStats`: inventory events seen, summaries rewritten, holds released.

## 9. Close (≈30 s)

- "Lexical search for exact words and SKUs, Voyage AI embeddings for intent, the Voyage reranker for precision, Automated Embedding to drop the embedding pipeline, grounded answers, and promises the store can keep: atomic reservations, cut-offs and capacity. All on one Atlas cluster, with one set of filters."
- What this is not: an order management system. No routing after checkout, carrier data, chosen delivery dates or reservation expiry. "This is the data foundation one runs on."

## Notes

- All products, stores and stock are fictional. Atlas and mock results can differ slightly; rehearse on the cluster you present on.
- Times and dates on screen follow the real clock (America/Denver). Late in the day every pickup reads "tomorrow" and ship dates move a day; check before you present.
- Settings: synonyms, stores, cut-offs and capacity in `profiles/northwind-outdoor/profile.json`; fuzzy in `FUZZY` (`catalog_demo/pipelines.py`); product copy in the `_story` fields of `profiles/northwind-outdoor/synthetic.json`.
- Turn off the write endpoints with `INVENTORY_SIMULATION=off` if the demo is shared beyond the presenter.
