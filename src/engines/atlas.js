import { INDEX, setActiveIndexes, keywordPipeline, keywordResultsPipeline, intentResultsPipeline, familyPipeline, rankFusionPipeline, facetDefs, autocompletePipeline, vectorPipeline, identifierQuery, categoryCountsPipeline } from '../pipelines.js';
import { vectorToArray } from '../vectors.js';
import { publicProjection } from '../access.js';

/** Atlas engine: runs real $search / $searchMeta / $vectorSearch / aggregation against MongoDB Atlas. */
export async function createAtlasEngine(profile, env = process.env) {
  const publicUri = env.MONGODB_URI_PUBLIC || env.MONGODB_URI;
  const accountUri = env.MONGODB_URI_ACCOUNT || publicUri;
  if (!publicUri) throw new Error('DATA_MODE=atlas requires MONGODB_URI_PUBLIC (+ MONGODB_URI_ACCOUNT) or MONGODB_URI');
  const leastPrivilege = !!(env.MONGODB_URI_PUBLIC && env.MONGODB_URI_ACCOUNT && env.MONGODB_URI_PUBLIC !== env.MONGODB_URI_ACCOUNT);
  const { MongoClient } = await import('mongodb');
  const compressors = (env.MONGODB_COMPRESSORS ?? 'zlib').split(',').map((x) => x.trim()).filter((x) => x && x !== 'none');
  const options = {
    appName: 'catalog-discovery-demo',
    // Single long-running demo server, low concurrency (a presenter + a few viewers):
    // - maxPoolSize: driver default (100) is ample; no override.
    // - minPoolSize 2: keep two warm connections so the first click after idle doesn't pay
    //   TCP+TLS+auth (~3 RTTs; measured RTT from a remote laptop ≈ 108 ms).
    // - compressors: zlib is built into the driver (no native add-on); worthwhile when the app runs
    //   far from the cluster. Set MONGODB_COMPRESSORS=none when co-located in the same region.
    // - serverSelectionTimeoutMS 8000: fail fast at startup if the cluster is unreachable.
    minPoolSize: Number(env.MONGODB_MIN_POOL_SIZE ?? 2),
    ...(compressors.length ? { compressors } : {}),
    serverSelectionTimeoutMS: 8000,
  };
  /*
   * Two clients = a database-enforced access boundary:
   *  - public client  (catalog_public_app):  find on products + catalog_meta only. Serves ALL catalog
   *    and search queries. It cannot read offers/account lists even if application code is wrong.
   *  - account client (catalog_account_app): additionally find on offers + account_lists. Used ONLY
   *    after the server has resolved an entitled persona.
   * With only MONGODB_URI set, both point to the same client (single-user fallback, labelled in status).
   */
  const client = new MongoClient(publicUri, { ...options, appName: 'catalog-discovery-demo-public' });
  const accountClient = leastPrivilege ? new MongoClient(accountUri, { ...options, appName: 'catalog-discovery-demo-account', minPoolSize: 1 }) : client;
  await Promise.all([client.connect(), leastPrivilege ? accountClient.connect() : null]);
  const dbName = env.MONGODB_DB || `catalog_demo_${profile.id.replace(/-/g, '_')}`;
  const db = client.db(dbName);
  const accountDb = accountClient.db(dbName);
  const products = db.collection('products');
  const offers = accountDb.collection(profile.accountData?.collection || 'offers');
  const accountProducts = accountDb.collection('products');
  const tag = (pipeline) => ({ executedBy: 'MongoDB Atlas', pipeline });
  const shown = (pipeline) => JSON.parse(JSON.stringify(pipeline, (k, v) => (k === 'queryVector' ? `<${v.length} floats>` : v)));
  // $rankFusion needs MongoDB 8.0+. HYBRID_FUSION=server|app overrides detection.
  const { version } = await db.admin().command({ buildInfo: 1 });
  const serverFusion = (env.HYBRID_FUSION || (Number(version.split('.')[0]) >= 8 ? 'server' : 'app')) === 'server';

  // Blue/green search indexes: follow the active-index pointer written by scripts/create-indexes.js.
  const meta = db.collection('catalog_meta');
  let activeIndexes = { ...INDEX, source: 'defaults (no catalog_meta pointer)' };
  async function refreshIndexes() {
    const doc = await meta.findOne({ _id: 'activeIndexes' }).catch(() => null);
    if (doc?.search && doc?.vector) {
      setActiveIndexes(doc);
      activeIndexes = { search: doc.search, vector: doc.vector, activatedAt: doc.activatedAt, previous: doc.previous, source: 'catalog_meta.activeIndexes' };
    }
  }
  await refreshIndexes();
  const refreshTimer = setInterval(refreshIndexes, Number(env.INDEX_POINTER_REFRESH_MS || 30000));
  refreshTimer.unref();

  return {
    mode: 'atlas',
    client,
    accountClient,
    leastPrivilege,
    get activeIndexes() { return activeIndexes; },
    refreshIndexes,
    async close() { clearInterval(refreshTimer); await client.close(); if (accountClient !== client) await accountClient.close(); },
    async keywordSearch(opts) {
      const pipeline = keywordPipeline(profile, opts);
      const defs = facetDefs(profile, opts.category);
      const [{ docs = [], meta = [], families } = {}] = await products.aggregate(pipeline).toArray();
      const m = meta[0] || { count: { total: 0 }, facet: {} };
      return {
        total: Number(m.count?.lowerBound ?? m.count?.total ?? docs.length),
        totalIsLowerBound: m.count?.lowerBound !== undefined && Number(m.count.lowerBound) >= 1000,
        ...(families ? { familyTotal: families[0]?.n ?? 0, familyTotalIsLowerBound: Number(m.count?.lowerBound ?? 0) > 400 } : {}),
        items: docs.map(({ score, ...doc }) => ({ doc, score: opts.q ? score : null })),
        facets: defs.map((d, i) => ({ ...d, buckets: (m.facet?.[`f${i}`]?.buckets || []).map((b) => ({ value: String(b._id), count: b.count })) })),
        debug: { ...tag(pipeline), roundTrips: 1 },
      };
    },
    async autocomplete(q) {
      const pipeline = autocompletePipeline(profile, q);
      const rows = await products.aggregate(pipeline).toArray();
      const seen = new Set();
      return { items: rows.filter((r) => !seen.has(r.name) && seen.add(r.name)), debug: tag(pipeline) };
    },
    serverVersion: version,
    serverFusion,
    async keywordResults(opts) {
      const pipeline = keywordResultsPipeline(profile, opts);
      const rows = await products.aggregate(pipeline).toArray();
      return { items: rows.map(({ score, ...doc }) => ({ doc, score })), debug: tag(pipeline) };
    },
    async intentResults(opts) {
      const pipeline = intentResultsPipeline(profile, opts);
      const rows = await products.aggregate(pipeline).toArray();
      return { items: rows.map(({ score, ...doc }) => ({ doc, score })), debug: tag(pipeline) };
    },
    async vectorSearch(opts) {
      const pipeline = vectorPipeline(profile, opts);
      const rows = await products.aggregate(pipeline).toArray();
      return { items: rows.map(({ score, ...doc }) => ({ doc, score })), debug: { executedBy: 'MongoDB Atlas Vector Search', plan: opts.plan, pipeline: shown(pipeline) } };
    },
    /** Single-round-trip hybrid retrieval; only defined when the server supports $rankFusion. */
    ...(serverFusion ? {
      async hybridSearch(opts) {
        const pipeline = rankFusionPipeline(profile, opts);
        const rows = await products.aggregate(pipeline).toArray();
        return {
          items: rows.map(({ score, scoreDetails, ...doc }) => ({ doc, score, via: (scoreDetails?.details || []).filter((d) => typeof d.rank === 'number').map((d) => `${d.inputPipelineName} #${d.rank}`) })),
          debug: { executedBy: `MongoDB Atlas $rankFusion (server ${version})`, roundTrips: 1, pipeline: shown(pipeline) },
        };
      },
    } : {}),
    async findByIdentifier(id) {
      const q = identifierQuery(profile, id);
      return { items: await products.find(q, { projection: publicProjection(profile) }).limit(5).toArray(), debug: { executedBy: 'MongoDB Atlas (indexed find)', find: q } };
    },
    async bySkus(skus) {
      return products.find({ _id: { $in: skus }, status: 'active' }, { projection: publicProjection(profile) }).toArray();
    },
    async familyWithOffers(productId, accountId) {
      const pipeline = familyPipeline(profile, { productId, accountId, offersCollection: offers.collectionName });
      // $lookup into offers requires the account client; anonymous requests stay on the public client.
      const rows = await (accountId ? accountProducts : products).aggregate(pipeline).toArray();
      return {
        items: rows.map(({ offer, ...doc }) => doc),
        offers: new Map(rows.filter((r) => r.offer?.[0]).map((r) => [r.sku, r.offer[0]])),
        debug: { executedBy: `MongoDB Atlas (1 aggregation${accountId ? ': indexed $match + $lookup offers, account client' : ', public client'})`, roundTrips: 1, pipeline },
      };
    },
    async family(productId) {
      const q = { productId, status: 'active' };
      return { items: await products.find(q, { projection: publicProjection(profile) }).sort({ _id: 1 }).limit(200).toArray(), debug: { executedBy: 'MongoDB Atlas (indexed find on productId)', find: q } };
    },
    async getAccountList(accountId, type) {
      return accountDb.collection('account_lists').findOne({ accountId, type });
    },
    async getOffers(accountId, skus) {
      const rows = await offers.find({ accountId, sku: { $in: skus } }).toArray();
      return new Map(rows.map((o) => [o.sku, o]));
    },
    async categoryCounts() {
      const pipeline = categoryCountsPipeline();
      const rows = await products.aggregate(pipeline).toArray();
      return { items: rows.map((r) => ({ category: r._id, count: r.count })), debug: tag(pipeline) };
    },
    async rawDocument(sku) {
      const doc = await products.findOne({ _id: sku });
      if (doc?.embedding) doc.embedding = vectorToArray(doc.embedding);
      return doc;
    },
    /** Embedding metadata of a stored product (the vectors queries will be compared with). */
    async embeddingInfo() {
      const doc = await products.findOne({ status: 'active' }, { projection: { _id: 0, embeddingMeta: 1 } });
      return doc?.embeddingMeta ? { model: doc.embeddingMeta.model, dims: doc.embeddingMeta.dims } : null;
    },
    async stats() { return { products: await products.estimatedDocumentCount(), offers: await offers.estimatedDocumentCount() }; },
  };
}
