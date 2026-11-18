import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { join, dirname, extname, normalize } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadProfile, publicProfile, facetFieldsFor } from './profile.js';
import { createCatalogService } from './catalog.js';
import { loadEnvFile } from './env.js';
import { createRag, createGenerator } from './rag.js';
import { createExperience } from './experience.js';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const PUBLIC = join(ROOT, 'public');
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml' };

export async function createApp(env = process.env) {
  const profile = loadProfile(env.PROFILE);
  const svc = await createCatalogService(profile, env);
  const rag = createRag(profile, svc, { generator: createGenerator(env) });
  svc.status.ragLabel = rag.label;
  svc.status.ragSimulated = rag.simulated;
  const ux = createExperience(profile, svc, rag);
  const allowedFilterPaths = new Set(profile.categories.flatMap((c) => facetFieldsFor(profile, c.id).map((f) => f.path)));

  function parse(url) {
    const u = new URL(url, 'http://local');
    const filters = {};
    for (const [k, v] of u.searchParams) {
      if (!k.startsWith('f.')) continue;
      const path = k.slice(2);
      if (!allowedFilterPaths.has(path) || path === 'category') continue; // only profile-defined facets are filterable
      (filters[path] ??= []).push(v);
    }
    return { u, q: u.searchParams.get('q') || '', category: u.searchParams.get('category') || undefined, filters, page: Math.max(1, Number(u.searchParams.get('page') || 1)) };
  }

  const handler = async (req, res) => {
    const send = (code, body) => { res.writeHead(code, { 'content-type': 'application/json', 'cache-control': 'no-store' }); res.end(JSON.stringify(body)); };
    try {
      const { u, q, category, filters, page } = parse(req.url);
      const personaId = req.headers['x-demo-persona'] || u.searchParams.get('persona') || undefined;
      const path = u.pathname;
      if (req.method !== 'GET') return send(405, { error: 'Read-only demo API' });
      if (path === '/api/profile') return send(200, publicProfile(profile));
      if (path === '/api/status') return send(200, svc.status);
      if (path === '/api/categories') return send(200, await svc.categories());
      if (path === '/api/search') return send(200, await svc.search({ q, category, filters, page, personaId }));
      if (path === '/api/autocomplete') return send(200, await svc.autocomplete(q));
      if (path === '/api/find') return send(200, await ux.find({ q, category, filters, page, personaId }));
      if (path === '/api/reorder') return send(200, await ux.reorder({ personaId }));
      if (path.startsWith('/api/families/')) {
        const r = await ux.family(decodeURIComponent(path.split('/').pop()), { personaId, sku: u.searchParams.get('sku') || undefined });
        return r ? send(200, r) : send(404, { error: 'Product family not found' });
      }
      if (path === '/api/ask') return send(200, await rag.ask({ q, category, filters, personaId }));
      if (path === '/api/semantic') return send(200, await svc.semantic({ q, category, filters, personaId }));
      if (path.startsWith('/api/products/')) {
        const r = await svc.product(decodeURIComponent(path.split('/').pop()), personaId);
        return r ? send(200, r) : send(404, { error: 'Product not found' });
      }
      if (path === '/api/under-the-hood') return send(200, await svc.under(u.searchParams.get('sku')));
      if (path.startsWith('/api/')) return send(404, { error: 'Unknown endpoint' });
      const file = normalize(join(PUBLIC, path === '/' ? 'index.html' : path));
      if (!file.startsWith(PUBLIC)) return send(403, { error: 'Forbidden' });
      try {
        const body = await readFile(file);
        res.writeHead(200, { 'content-type': TYPES[extname(file)] || 'application/octet-stream' });
        return res.end(body);
      } catch { return send(404, { error: 'Not found' }); }
    } catch (err) {
      console.error(err);
      return send(500, { error: 'The catalog service hit an error. Check the server log.', detail: err.message });
    }
  };
  return { server: createServer(handler), svc, profile, rag, ux };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  loadEnvFile();
  const { server, svc } = await createApp();
  const port = Number(process.env.PORT || 3000);
  server.listen(port, () => {
    console.log(`\n${svc.status.retailer} catalog demo → http://localhost:${port}`);
    console.log(`  data mode: ${svc.status.mode} | search: ${svc.status.searchLabel}`);
    console.log(`  vector:    ${svc.status.vectorLabel}`);
    console.log(`  rag:       ${svc.status.ragLabel}\n`);
  });
}
