# Presenter Script (≈12 minutes): Northwind Trail Supply on MongoDB Atlas

> **Story:** one outdoor catalog on Atlas, and everything a shopper needs before checkout.
> 1. **Find it**: Atlas Search for exact words, typos and SKUs; Vector Search with **Voyage AI** embeddings for intent; the **Voyage AI reranker** for precision; **Automated Embedding** created live.
> 2. **Ask about it**: grounded answers with SKU citations (RAG with Claude).
> 3. **Get it**: **available to promise**: pickup today, delivery dates with cut-offs, store pickup capacity, and no overselling; then a **cart and checkout** that holds stock on add and sells it in one transaction.
>
> Short on time (≈6 min)? Do beats 1, 2, 3, 4 and 7b, and skip 2b, 5, 5b, 6, 7 and 8.

## How to use this script

Each beat has the same four parts, so the audience always knows *why* they are looking at something before they see *how* it works:

| Part | What you do | Audience |
|---|---|---|
| **Problem** | State the shopper's or business's problem in one sentence. | Everyone |
| **Show** | The clicks. | Everyone |
| **Explain** | First the plain-language version, then (→ *Tech*) the MongoDB detail for developers. Skip the *Tech* line for a business-only audience. | Mixed |
| **Takeaway** | One sentence to say out loud and pause on. | Everyone |

**The app explains itself.** Turn on **Presenter mode**, then keep **Explain** on (next to it):
- Each tab opens with a **Lesson** card: the problem, how it works in 4–5 steps, example queries with *what to notice*, and the MongoDB features involved. Collapse it once you've covered it; it stays collapsed for that tab.
- Below every result there's a **What just happened** panel: the route the query took, each search that ran, how the results were merged and reranked, and what the persona is allowed to see. It's built from the real response, so the numbers are the ones on screen.
- Dotted-underlined words (ANN, RRF, cross-encoder, TTL…) show a definition on hover; click one, or **Glossary**, for the full list.
- In the product page's ATP table, a **Read it** line does the arithmetic for the home store, and each action (Reserve, POS sale, Race, Expire holds) ends with **What this shows**.
- In **Under the hood**, each tab has a one-line caption saying what you're looking at.

If you'd rather talk over a clean screen, untick **Explain**; everything else stays as it was.

**The learning arc.** Each beat answers the limitation the previous one exposed:

```
words (1) → words fail on intent (2) → meaning (3) → meaning blurs details (4) → precision
      → no embedding pipeline to run (5) → answers, not lists (6) → a promise the store can keep (7) → a cart that can't oversell (7b)
```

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
- **Browser:** open http://localhost:3000 and turn on **Presenter mode** (and **Explain**). Check the badges: **green** = live on Atlas, **amber** = simulated; say which one the audience sees.
- **Clean state:** on any product page in presenter mode, **Reset this SKU** puts that SKU's stock back and clears **all of today's pickup slots**. Do it once before you start.
- **Mock fallback** (no cluster): `PROFILE=northwind-outdoor DATA_MODE=mock EMBEDDING_MODE=app uv run python -m catalog_demo.server`. With `VOYAGE_API_KEY` set, embeddings and reranking are still real Voyage calls. Skip beat 5; ATP runs in memory.

---

## 1. Atlas Search: exact words, typos, synonyms (≈1.5 min)

- **Problem:** "Shoppers type fast and badly: typos, their own words for things, half a word. They still expect the right product, instantly."
- **Show:** tab **Atlas Search (lexical · SKU)**.
  1. Search `headlamp`, then `hedlamp` and `headlmap`: same headlamps. `tnet` finds tents too.
  2. Chips `sleping bag` and `titanium pot`, then type `head torch` and `puffy`.
  3. Type `hedl` and pause for the **autocomplete**. Search `NW-100001`.
  4. Pick **Headlamps**, then a **Brightness** facet.
- **Explain:**
  - "Atlas Search keeps an index of every word, like the index at the back of a book, next to the collection. It updates automatically as products change."
  - "One-character typos are tolerated, as long as the first letter is right, and they rank below exact hits."
  - "Synonyms live in a collection the merchandiser owns: head torch = headlamp, puffy = down jacket. No redeploy."
  - "A SKU is not a search: it's an exact lookup, about 80 ms, one result or none, no relevance guessing."
  - "Filters decide *what* appears; scoring only decides the *order*. Results, facet counts and the total come back in one query."
  - → *Tech:* `$search` with `compound`: `should` holds weighted `text` per boost tier, a `phrase` boost, `fuzzy` (`maxEdits: 1`, `prefixLength: 1`) and `autocomplete` (edgeGram); `filter` holds `equals` on `token` fields. The `facet` collector + `$$SEARCH_META` return page, buckets and count in one round trip. Point at **What just happened** → step "Filtered, counted and built the facets in the same query".
- **Takeaway:** "Keyword search is precise, fast and explainable, and it forgives typos."

## 2. Where keywords fall short (≈1 min)

- **Problem:** "Shoppers often describe a *need*, not a product name."
- **Show:** still on Atlas Search: `safe drinking water from a stream`, `see the trail before sunrise`, `stay warm on a freezing night in the mountains`. The lesson card's last *Try this* chip is one of these.
- **Explain:** results are a water sandal, a trail runner, a headlamp. "Keyword search matched *water*, *trail* and *night*. It doesn't know the shopper needs a filter, a headlamp or a sleeping bag."
- **Takeaway:** "Words are not meaning. We need a second kind of search."

## 2b. Fix it without a developer: merchandising (≈1.5 min, presenter mode)

- **Problem:** "Shoppers search *flashlight*; the catalog says *headlamp*. And the buyer wants this season's tent at the top for *tent*. Today both need a ticket to engineering."
- **Show:**
  1. Atlas Search tab: `flashlight` → *0 products*.
  2. **Merchandising** (presenter strip) → add `flashlight, headlamp` → close → search again: headlamps (a few seconds on Atlas).
  3. Search `tent`, then **📌 Pin for "tent"** on a card further down: it moves to the top with a 📌 badge. Pick **Footwear** with the same query: the pinned tent disappears, because filters still decide what may appear. **What just happened** lists the pin.
  4. Remove the synonym and unpin in the Merchandising dialog.
- **Explain:** "Synonyms are documents in a collection the search index reads; a pin is a rule document read on each search and applied inside `$search`. No code change, no re-index, no deploy."
  - → *Tech:* `synonyms` collection behind the index's synonym mapping; `search_rules` keyed by the normalised query; a constant-score `in` clause on `productId` in `compound.should`.
- **Takeaway:** "The business tunes search; MongoDB applies it on the next query."

## 3. Vector Search with Voyage AI embeddings (≈1.5 min)

- **Problem:** "How do you find a product when it doesn't contain any of the shopper's words?"
- **Show:** tab **Describe it (Vector Search)**, same three queries: a squeeze filter, a headlamp, a sleeping bag. Then `make my morning coffee at camp` (a canister stove). Then category **Footwear** + `something to keep my feet dry on rainy hikes`.
- **Explain:**
  - "Every product's public text was turned into a list of 1024 numbers, an *embedding*, that captures what it means. Similar meaning, similar numbers."
  - "The shopper's words are turned into numbers the same way, and Atlas finds the closest products."
  - "No product says *before sunrise*; the headlamp copy says *pre-dawn alpine starts*. Open a card's **Why it matched**: often there are no shared words at all."
  - "Filters still apply: with *Footwear* selected, only footwear is searched. Stock and prices are never embedded."
  - → *Tech:* Voyage AI `voyage-4-large` (1024 dims), `input_type=document` for products and `query` for the search. `$vectorSearch` must be the first stage; the pre-filter uses indexed `filter` fields. **What just happened** shows the planner's choice: ANN with `numCandidates = 20 × limit`, 40× with attribute filters, or exact ENN when the filter leaves < 5% of the catalog.
- **Takeaway:** "Vector search finds intent. Similarity is a discovery signal, not proof that two products are equivalent."

## 4. The Voyage AI reranker (≈1.5 min)

- **Problem:** "An embedding squeezes a whole product into one vector, so decisive details like *for one person* or *lightest* get blurred."
- **Show:** tab **Voyage AI (embed + rerank)**. Walk the three cards: **embedding model**, **vector index** (`vector`: the app stores the vectors), **reranker** (`rerank-3`, rescoring 3× the results shown, called through MongoDB's Voyage AI endpoint). Run `lightweight tent for backpacking`.
- **Explain:**
  - "Two stages. Stage 1, vector search, is fast and casts a wide net. Stage 2, the reranker, is slower but reads the query and each product *together*."
  - "Left: one `$vectorSearch` in similarity order. Right: the same candidates after the reranker. ▲/▼ show what moved." The **How to read this** line and the **Biggest move** step say the same.
  - "The **1-person** Featherline UL moves from #3 to #1: for one backpacker, *lightweight* means the smallest tent."
  - If asked: the reranker isn't always "more right". `shoes for crossing rivers` puts waterproof boots (*creek crossings*) above water sandals. "That's why reranking is a per-surface switch, evaluated on real queries (`scripts/eval_semantic.py`)."
  - → *Tech:* a cross-encoder scores (query, document) pairs; cosine similarity compares two independently computed vectors. On Atlas: about 0.45 s for vector search plus 0.3 s for reranking. Expand **Vector index definition**: `type: "vector"` on `embedding`, plus `filter` fields, including `availability.pickupStores` (used in beat 7).
- **Takeaway:** "Recall first, precision second, and measure before you switch it on."

## 5. Live: Automated Embedding index (≈2 min, Atlas only)

- **Problem:** "So far *our app* calls Voyage for every product and every query. That's a pipeline to build, run and keep in sync."
- **Show:** in a terminal:
  ```bash
  PROFILE=northwind-outdoor MONGODB_URI_WRITER= uv run scripts/demo_autoembed.py
  ```
  1. Current indexes and the blue/green pointer.
  2. The `autoEmbed` definition: `{"type": "autoEmbed", "modality": "text", "path": "embeddingText", "model": "voyage-4-large", …}`.
  3. Create → READY (about a minute) → cut over.

  Refresh the **Voyage AI** tab: the index card says **autoEmbed** and "Embedded by: MongoDB Atlas". Rerun the query.
- **Explain:**
  - "No vectors in our documents and no embedding code in our app. Atlas calls Voyage AI itself, on every insert and update."
  - "The new index was built next to the live one; the live index served queries the whole time, then we switched a pointer."
  - "The app now sends query *text*; Atlas embeds it with the index's model. Vector search went from about 465 ms to 240 ms in our test, because there's no separate embedding call."
  - → *Tech:* the cutover is a `catalog_meta.activeIndexes` pointer, including `vectorMode`; running apps follow it without a restart.
- **Takeaway:** "Same results, one less pipeline to own, and faster."
- After the show: `PROFILE=northwind-outdoor MONGODB_URI_WRITER= uv run scripts/demo_autoembed.py --back`.

### 5b. Optional: insert a product live (≈2 min, Atlas with `autoEmbed`)

- **Problem:** "How much work is it to make a *new* product findable by meaning?"
- **Show:** follow `docs/live-insert/README.md`.
  1. Smart search `NW-100321`: nothing.
  2. Paste step 1 of `docs/live-insert/queries.mongosh.js` (a solar lantern plus its stock).
  3. Run `build_families.py`.
  4. After ~10 s: `NW-100321`, `solar lantrn` on the Atlas Search tab, and *"something to light up my campsite at night and recharge my mobile"* on Describe it all find it.
- **Explain:** "We wrote one document, with no vector in it. The `autoEmbed` index sent its text to Voyage AI on insert; the search index updated itself. None of the words in that description are in the product's text."
- **Takeaway:** "No application change and no embedding pipeline: one write and it's searchable by words and by meaning."
- Clean up afterwards (commands in that README). Run this beat while the `autoEmbed` index is active, i.e. after beat 5 and *before* its `--back` rollback; with an app-embedded index the new product has no vector and only keyword and SKU search find it.

## 6. Ask: grounded answers (≈1 min)

- **Problem:** "Some shoppers ask a question. An LLM on its own would happily invent a product."
- **Show:** tab **Ask (RAG)**: *How can I get clean drinking water on the trail?* The badge names the model: **Anthropic claude-opus-5-5 via gateway** or **OpenAI gpt-6.1-terra via gateway**. Then switch to the member persona.
- **Explain:**
  - "First the database finds the relevant products. Then the model writes the answer *only* from those excerpts and cites SKUs you can click (filters, purifiers)."
  - "A citation to anything that wasn't retrieved is flagged with ⚠."
  - "As a member, prices appear on the cards, but prices and stock are never sent to the model."
  - "The model is swappable: same retrieval, same guardrails, Claude or OpenAI through one gateway setting."
  - → *Tech:* hybrid retrieval: `$vectorSearch` + `$search` fused in one `$rankFusion` query (reciprocal rank fusion; **What just happened** shows the weights and which lists found the top product). Then Voyage reranking, then generation. About 0.6 s retrieval plus 2.5–5 s generation.
- **Takeaway:** "The database decides what's true; the model only phrases it."

## 7. Available to promise: "In stock" isn't a promise (≈3.5 min)

*Persona **Alex (loyalty member)**, home store Boulder.*

- **Problem:** "'In stock' on a product page isn't a promise. The shopper wants to know *when* and *where*, and the store must never sell the same last unit twice."
- **Show and explain**, step by step:
  1. **On the cards.** Search `tent`. Each card shows **🚚 Arrives Wed Dec 16** and, where it applies, **📍 Pickup today at Boulder**. "Delivery dates depend on the clock, so they're computed for the cards on screen with one indexed query (about 200 ms), never stored in the search index."
  2. **Filter by pickup.** Click **📍 Pickup today at Boulder**. "Only products Boulder can promise today. It's an ordinary Atlas Search filter on a small summary field, and the same field works as a `$vectorSearch` pre-filter." Try `sleeping bag` with the filter on.
  3. **The promise.** Open a product. The buy box says *Pickup today at Boulder — 2 available · order within 5 h 26 min* and *Ship to home — arrives Wed Dec 16–Fri Dec 18 · order within 1 h 26 min*. "Cut-off times are store-local: order after 15:00 and the ship date moves a business day; after 18:00, pickup becomes tomorrow." Switch to **Guest**: stock bands only (In stock / Low stock), no counts. Switch back to Alex.
  4. **The math.** **ATP by location**, and read the **Read it** line aloud: "On hand minus reserved minus safety stock. Safety stock is kept back for walk-in customers. Fort Collins has units on the shelf but isn't selling online yet, so it promises nothing. The **Slots** column is today's pickup capacity." Open the **All options** tab: each colour or size shows its availability from the same numbers ("In stock · 9"), and *In stock in other options* only suggests variants that can really be promised. "One source of truth: the buy box, the cards and every list read the inventory collection."
  5. **A store sale.** Click **POS sale** at Boulder: ATP drops. "A walk-in sale can use safety stock; online orders can't. Only the inventory document changed: no search re-indexing."
  6. **No overselling.** Click **Race** at Denver: two shoppers ask for every remaining unit at the same moment. One wins, one gets *another order got there first*. "One conditional update, `atp >= qty`. No locks, no separate inventory service." (If neither wins, the request needs more pickup slots than Denver has left today; use a location without a Slots limit or **Reset this SKU** first. The **What this shows** note explains which case you hit.)
  7. **Search follows stock, asynchronously.** Denver hit zero. Click **Refresh** under the table: the search summary no longer lists Denver. "The request only wrote the inventory. A **change stream** on `inventory` noticed a store crossed zero and rewrote the product's search summary in under a second. Writes from a real POS or OMS would be picked up the same way."
  8. **Holds expire by themselves.** The **Holds** box shows Denver's hold, expiring in 15 minutes. Click **Expire holds now**. "Atlas's **TTL index** deletes expired holds (its monitor runs about once a minute). A second change stream sees the deleted hold, thanks to **pre-images**, and gives the units and the pickup slot back, exactly once, even if the event were delivered twice." After about a minute, **Refresh**: Denver's ATP is back and Denver is back in the search summary.
  9. **Pickup capacity.** "Boulder can prepare 3 pickup orders a day." Click **Reserve 1** at Boulder on three different products (open each from the pickup-filtered list); the Slots column goes 1/3, 2/3, 3/3. Open a fourth product: its buy box and card now say **Pickup tomorrow at Boulder (today's pickup slots are full)**. Click **Reserve 1**: *Reserved 1 at Boulder … Pickup slots tomorrow: 1/3*. "The promise and the booking follow the same rule: today is full, so this order takes tomorrow's slot. The stock and the slot are taken in one multi-document transaction: both or neither." (After 18:00 store time every pickup is *tomorrow* for the same reason: past the cut-off.)
  10. **Reset this SKU** (clears today's slots too).
- → *Tech:* `inventory` (one document per location × SKU, validator rejects negative stock); reservation = `findOneAndUpdate({_id, atp: {$gte: qty}}, {$inc: {reserved: qty, atp: -qty}})`; stock + slot in a transaction with `readConcern: snapshot`, `writeConcern: majority`; `reservations` with a TTL index and `changeStreamPreAndPostImages`; idempotent release via `reservation_releases` keyed by the hold `_id`.
- **Takeaway:** "Atomic reservations, cut-offs and capacity: promises the store can keep, on the same database as the catalog."

## 7b. Cart and checkout: hold, then sell (≈2.5 min)

*Persona **Alex**. Presenter mode and Explain on. Run **Reset this SKU** on the products you'll use.*

- **Problem:** "Two shoppers want the last tent. If *add to cart* only remembers the item, both reach checkout and one is disappointed. If it sells the item, abandoned carts lock stock away for ever."
- **Show and explain:**
  1. **Add.** Open a tent, Qty 2, **Ship to home**, **Add to cart**. Then look at the ATP table: *Reserved* +2, ATP −2, a hold listed, on hand unchanged. "One transaction: the conditional reservation, a hold that expires in 15 minutes, and the line pushed into my cart document. Nothing is sold yet." Open **MongoDB operation** under the message: three writes in one transaction (inventory, hold, cart).
  2. **The cart.** Click 🛒 **Cart**. The countdown per line is the hold. Add a second product with **Pick up at Boulder**: "Pickup lines also take a pickup slot, in the same transaction: today's, or tomorrow's if the buy box promised tomorrow. The line keeps its day ('Pickup today at Boulder') even when the store fills up afterwards."
  3. **Change quantity.** Press **+** until it's refused: "Not enough units left to hold: refused, and nothing changed." Press **−**: the unit goes back at once.
  4. **Walk away.** **Let holds expire now**, then **Place order**: refused, no order, the other line still held. "A transaction is all or nothing. On Atlas the TTL index deletes the expired hold within about a minute and the change stream gives the units back." Click **Add again**.
  5. **Checkout.** **Place order**: the confirmation shows the order number and each line's promise. Back on the product: *On hand* −2, *Reserved* back, ATP unchanged. "Held units became a sale: they left the shelf and the reservation together. The order was written and the cart deleted, in one transaction. A marker makes sure the change stream can't give sold units back."
  6. Optional: **Race** on a product's last units from two browser windows with **Add to cart**: one gets them, the other is refused.
  7. **Guest checkout.** Switch to **Guest shopper**: cards show the public price with *Members pay less*; the buy box offers pickup at any store or delivery. Add to cart and **Place order** at list price. Switch back to **Alex**: the same tents show the list price struck through, the member price and *save NN%*, and the cart shows the total saved. "Guests get a cart tied to their browser; members get theirs tied to the account and pay their own price."
- → *Tech:* `carts` (one per account, `items` capped by `$jsonSchema maxItems` and by the upsert filter, TTL on `expiresAt`), `orders` (validator, `{accountId, placedAt}` index), holds in `reservations` with `cartId`, checkout = `findOne` hold (not expired) → update pipeline `onHand −qty, reserved −qty` → insert marker → delete hold, for every line → insert order → delete cart.
- **Takeaway:** "Hold on add, sell on checkout, release on expiry: each step is one atomic write, so the cart can't oversell."

## 8. Under the hood (optional, ≈1 min)

- **Problem:** "Is this real, or slideware?"
- **Show:** **Under the hood** → *Product document* (`availability.pickupStores`, `embeddingText`), *Atlas Search index*, *Vector Search index* (`availability.pickupStores` filter), *Last query* (the exact `$search` / `$vectorSearch` / `$rankFusion` pipeline). The caption above each tab says what it is. `GET /api/status` → `changeStreamStats`: inventory events seen, summaries rewritten, holds released.
- **Explain:** "Collections: `products` and `product_families` for discovery, `inventory` (one document per store × SKU, with a validator that rejects negative stock), `pickup_capacity` (one document per store per day, TTL), `reservations` (holds, TTL + change-stream pre-images), `reservation_releases` (makes releases idempotent), `carts` (one bounded cart per account, TTL) and `orders`, `offers` for member prices. Every definition is generated from the retailer profile."
- **Takeaway:** "Everything you saw is a standard MongoDB query you can read and copy."

## 9. Close (≈30 s)

- **Recap the arc:** "Lexical search for exact words and SKUs, Voyage AI embeddings for intent, the Voyage reranker for precision, Automated Embedding to drop the embedding pipeline, grounded answers, promises the store can keep (atomic reservations, cut-offs and capacity) and a cart that holds stock and sells it in one transaction. All on one Atlas cluster, with one set of filters."
- **What this is not:** an order management system. No payment, routing after checkout, carrier data or customer-chosen delivery dates. "This is the data foundation one runs on."

## Questions the audience usually asks

| Question | Short answer | Where to show it |
|---|---|---|
| "Why not only vector search?" | It can't do exact SKUs, typo-tolerant names or exact filters reliably, and it's harder to explain. Smart search routes each query to the right kind. | Smart search lesson card; beat 2 |
| "Does the reranker always help?" | No. It costs about 250 ms and can reorder in ways you don't want (`shoes for crossing rivers`). Measure per surface. | Beat 4; `scripts/eval_semantic.py` |
| "What if the shopper never checks out?" | The hold expires (TTL index) and a change stream returns the units; the cart line shows *hold expired*. Abandoned carts themselves expire after 24 h. | Beat 7b step 4 |
| "Can two shoppers both buy the last unit?" | No: adding to the cart is a conditional update inside a transaction; exactly one matches. Verified with three concurrent adds on Atlas. | Beat 7 Race, beat 7b step 6 |
| "Can the LLM see prices?" | No. Prices and stock are never embedded and never sent to the model. | **What just happened** on Ask; *Last query* → prompt |
| "What happens if the reranker is down?" | Results come back in first-stage order; search stays up. (An LLM failure is not handled gracefully yet: the Ask request returns an error.) | **What just happened** → "Reranker unavailable" step |
| "How is this kept in sync with the ERP?" | Upserts from the source system; change streams keep derived data (search summary) in line. | `docs/SAP_AND_RAG.md` |

## Notes

- All products, stores and stock are fictional. Atlas and mock results can differ slightly; rehearse on the cluster you present on.
- Times and dates on screen follow the real clock (America/Denver). Late in the day every pickup reads "tomorrow" and ship dates move a day; check before you present.
- Settings: synonyms, stores, cut-offs and capacity in `profiles/northwind-outdoor/profile.json`; fuzzy in `FUZZY` (`catalog_demo/pipelines.py`); product copy in the `_story` fields of `profiles/northwind-outdoor/synthetic.json`. Lesson cards, glossary and step explanations are in `public/learn.js`.
- Turn off the write endpoints with `INVENTORY_SIMULATION=off` if the demo is shared beyond the presenter.
