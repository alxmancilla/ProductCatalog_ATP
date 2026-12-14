# Presenter Script (≈8 minutes): Northwind Trail Supply, Atlas Search + Voyage AI

> Story: one outdoor catalog, three ways to find things. **Atlas Search** for what shoppers type exactly, **Vector Search with Voyage AI embeddings** for what they mean, and the **Voyage AI reranker** to put the best match first. It ends with creating an **Automated Embedding (`autoEmbed`)** index live.

**Setup**
- Atlas mode (recommended): the Northwind DB users need access to `catalog_demo_northwind_outdoor` (see `docs/SECURITY_AND_OPERATIONS.md`). Then:
  ```bash
  PROFILE=northwind-outdoor uv run scripts/seed.py
  PROFILE=northwind-outdoor EMBEDDING_MODE=app uv run scripts/create_indexes.py   # start app-embedded, so the autoEmbed beat has something to switch from
  PROFILE=northwind-outdoor uv run python -m catalog_demo.server
  ```
- Mock fallback (no cluster): `PROFILE=northwind-outdoor DATA_MODE=mock EMBEDDING_MODE=app uv run python -m catalog_demo.server`. With `VOYAGE_API_KEY` set, embeddings and reranking are still real Voyage AI calls; only the database side is simulated. Skip beat 5 in mock mode.
- Open http://localhost:3000, turn on **Presenter mode**. Check the badges: **green** = Atlas, **amber** = simulated. Say which one the audience is seeing.

---

**1. Atlas Search: exact words, typos, synonyms (0:00–1:30)**
- Tab **Atlas Search (lexical · SKU)**. Search `headlamp`, then `hedlamp`: same results. "One-character typos are tolerated (`fuzzy`, `maxEdits: 1`, first letter must match) and rank below exact hits."
- Click the chip `sleping bag`, then type `head torch` and `puffy`. "Synonyms come from a collection the merchandiser owns: head torch = headlamp, puffy = down jacket."
- Type `hea` and pause for the **autocomplete**. Search `NW-100001`: an exact SKU lookup, no relevance guessing.
- Pick **Headlamps** and a **Brightness** facet. "Facets, counts and results come back in one `$search` query."

**2. Where keywords fall short (1:30–2:30)**
- Still on Atlas Search, search `safe drinking water from a stream`, then `see the trail before sunrise`.
- Point at the results: water sandals and trail runners. "Keyword search matched *water* and *trail*. It doesn't know the shopper needs a filter or a headlamp."

**3. Vector Search with Voyage AI embeddings (2:30–4:00)**
- Tab **Describe it (Vector Search)**. Run the same two queries: water filters and purifiers, then headlamps.
- "Every product's public text was embedded with Voyage AI (`voyage-4-large`, 1024 dims). The query is embedded the same way, and `$vectorSearch` finds the closest products. No product says *before sunrise*; the headlamp copy says *pre-dawn alpine starts*."
- Try `stay warm on a freezing night in the mountains` and `make my morning coffee at camp`.
- Pick the **Footwear** category and run `something to keep my feet dry on rainy hikes`. "Structured pre-filters are applied inside `$vectorSearch`."

**4. The Voyage AI reranker (4:00–5:30)**
- Tab **Voyage AI (embed + rerank)**. Walk the three cards: **embedding model**, **vector index** (`vector`: the app stores the vectors), **reranker** (`rerank-3`, rescoring 3× the results shown).
- Run `very light shelter for long-distance hiking` (or `lightweight tent for backpacking`).
- "Left: one `$vectorSearch`, in embedding-similarity order. Right: the same candidates rescored by a cross-encoder that reads the query and each product together. ▲/▼ show what moved. Embeddings are fast at finding candidates; the reranker is precise at ordering them." Point to the two timings.
- Expand **Vector index definition**: `type: "vector"` on `embedding` plus `filter` fields.

**5. Live: Automated Embedding index (5:30–7:30, Atlas only)**
- In a terminal:
  ```bash
  PROFILE=northwind-outdoor uv run scripts/demo_autoembed.py
  ```
  1. Current indexes and the blue/green pointer.
  2. The `autoEmbed` definition: `{"type": "autoEmbed", "modality": "text", "path": "embeddingText", "model": "voyage-4-large", …}`. "No vectors in our documents and no embedding code in our app. Atlas calls Voyage AI itself, on every insert and update."
  3. Create → wait for READY (about a minute on the 700-SKU Masters run) → cut over. "The live index served queries the whole time."
- Refresh the **Voyage AI** tab: the vector index card now says **autoEmbed**, and "Embedded by" says *MongoDB Atlas*. Rerun a query. "Now the app sends query *text*; Atlas embeds it with the same model the index uses."
- Undo after the demo: `PROFILE=northwind-outdoor uv run scripts/demo_autoembed.py --back`.

**6. Close (7:30–8:00)**
- "Lexical search for exact words and SKUs, Voyage AI embeddings for intent, the Voyage reranker for precision, all in one Atlas collection with one set of filters. Automated Embedding removes the embedding pipeline entirely."
- Optional: **Smart search** tab, where the single box routes each query to the right engine; **Ask (RAG)** with *How can I get clean drinking water on the trail?*

**Notes**
- All products are fictional. Atlas Search and Atlas Vector Search results can differ slightly from the mock; rehearse on the cluster you present on.
- Synonyms and fuzzy settings: `profiles/northwind-outdoor/profile.json` and `FUZZY` in `catalog_demo/pipelines.py`. Product copy: `_story` fields in `profiles/northwind-outdoor/synthetic.json`.
