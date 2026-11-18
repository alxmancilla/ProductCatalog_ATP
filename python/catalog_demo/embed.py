"""
Embedding providers.
 - voyage: real Voyage AI embeddings (requires VOYAGE_API_KEY). Documents use input_type=document,
   queries use input_type=query, as recommended by Voyage AI.
 - local:  SIMULATED embeddings. Feature hashing of tokens, bigrams and profile concept hints into a
   fixed-size vector. Deterministic, offline, and clearly NOT a learned semantic model.
   Bit-for-bit identical to the Node.js implementation.
"""
from __future__ import annotations

import math
import os
from typing import Mapping

import httpx

from .jsutil import imul, to_fixed
from .text import concepts_in, tokenize


def create_embedder(profile: dict, env: Mapping[str, str] | None = None):
    env = os.environ if env is None else env
    provider = (env.get('EMBEDDING_PROVIDER') or ('voyage' if env.get('VOYAGE_API_KEY') else 'local')).lower()
    if provider == 'voyage':
        if not env.get('VOYAGE_API_KEY'):
            raise ValueError('EMBEDDING_PROVIDER=voyage requires VOYAGE_API_KEY')
        return VoyageEmbedder(env)
    return LocalEmbedder(profile, int(env.get('LOCAL_EMBEDDING_DIMS') or 512))


class VoyageEmbedder:
    simulated = False

    def __init__(self, env: Mapping[str, str]):
        self.model = env.get('VOYAGE_MODEL') or 'voyage-4-lite'
        # voyage-4 family models share an embedding space: documents can be embedded with a larger model
        # and queries with a smaller/faster one. Defaults to the document model.
        self.query_model = env.get('VOYAGE_QUERY_MODEL') or self.model
        self.dims = int(env.get('VOYAGE_DIMS') or 1024)
        self._base = (env.get('VOYAGE_BASE_URL') or 'https://api.voyageai.com/v1').rstrip('/')
        self._key = env['VOYAGE_API_KEY']
        self.id = f'voyage:{self.model}'
        self.label = f"Voyage AI {self.model}{f' (queries: {self.query_model})' if self.query_model != self.model else ''} ({self.dims} dims)"

    async def _call(self, inputs: list[str], input_type: str, model: str | None = None) -> list[list[float]]:
        async with httpx.AsyncClient(timeout=60) as client:
            res = await client.post(f'{self._base}/embeddings',
                                    headers={'authorization': f'Bearer {self._key}'},
                                    json={'input': inputs, 'model': model or self.model, 'input_type': input_type,
                                          'output_dimension': self.dims})
        if res.status_code >= 400:
            raise RuntimeError(f'Voyage AI embeddings failed: {res.status_code} {res.text}')
        data = sorted(res.json()['data'], key=lambda d: d['index'])
        return [d['embedding'] for d in data]

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), 128):
            out.extend(await self._call(texts[i:i + 128], 'document'))
        return out

    async def embed_query(self, text: str) -> list[float]:
        return (await self._call([text], 'query', self.query_model))[0]


def create_reranker(env: Mapping[str, str] | None = None):
    """
    Voyage AI reranker (cross-encoder). Enabled when VOYAGE_API_KEY is set; disable with RERANK=off.
    Returns None when unavailable so callers keep the first-stage retrieval order.
    """
    env = os.environ if env is None else env
    mode = (env.get('RERANK') or '').lower()
    if mode in ('off', 'false', '0') or not env.get('VOYAGE_API_KEY'):
        return None
    if (env.get('EMBEDDING_PROVIDER') or '').lower() == 'local' and mode != 'on':
        return None
    return VoyageReranker(env)


class VoyageReranker:
    def __init__(self, env: Mapping[str, str]):
        self.model = env.get('VOYAGE_RERANK_MODEL') or 'rerank-3'
        self._base = (env.get('VOYAGE_BASE_URL') or 'https://api.voyageai.com/v1').rstrip('/')
        self._key = env['VOYAGE_API_KEY']
        self.id = f'voyage:{self.model}'
        self.label = f'Voyage AI {self.model}'

    async def rerank(self, query: str, documents: list[str], top_k: int | None = None) -> list[dict]:
        """Returns [{'index', 'score'}] sorted by relevance (descending)."""
        if not documents:
            return []
        body = {'query': query, 'documents': documents, 'model': self.model, 'truncation': True}
        if top_k:
            body['top_k'] = top_k
        async with httpx.AsyncClient(timeout=30) as client:
            res = await client.post(f'{self._base}/rerank', headers={'authorization': f'Bearer {self._key}'}, json=body)
        if res.status_code >= 400:
            raise RuntimeError(f'Voyage AI rerank failed: {res.status_code} {res.text}')
        return [{'index': d['index'], 'score': d['relevance_score']} for d in res.json()['data']]


# voyage-4 family models share one embedding space, so documents and queries may use different members.
VOYAGE_4_FAMILY = {'voyage-4-large', 'voyage-4', 'voyage-4-lite', 'voyage-4-nano'}


def check_embedding_compatibility(stored: dict | None, embedder) -> dict:
    """
    Can queries from `embedder` be compared with documents embedded as `stored` ({'model': id, 'dims'})?
    A dimension mismatch makes $vectorSearch fail; a model mismatch silently degrades relevance, which is worse.
    """
    if not stored or not stored.get('model'):
        return {'ok': True, 'reason': 'no stored embedding metadata to compare'}
    if stored.get('dims') != embedder.dims:
        return {'ok': False, 'fatal': True, 'reason': f"stored vectors have {stored.get('dims')} dims but {embedder.id} produces "
                                                      f"{embedder.dims}. Re-seed or set VOYAGE_DIMS={stored.get('dims')}."}
    doc_model = stored['model'].removeprefix('voyage:')
    query_model = getattr(embedder, 'query_model', None) or embedder.model
    if stored['model'] == embedder.id and query_model == embedder.model:
        return {'ok': True, 'reason': f'stored embeddings match {embedder.id}'}
    if doc_model in VOYAGE_4_FAMILY and query_model in VOYAGE_4_FAMILY:
        return {'ok': True, 'reason': f'voyage-4 shared space (documents: {doc_model}, queries: {query_model})'}
    return {'ok': False, 'reason': f"documents were embedded with {stored['model']} but queries use {query_model}; similarity "
                                   f"scores are meaningless. Re-seed (uv run scripts/seed.py) or set VOYAGE_MODEL to match."}


def fnv(s: str) -> int:
    """32-bit FNV-1a over UTF-16 code units (same as the JS charCodeAt loop)."""
    h = 0x811C9DC5
    b = s.encode('utf-16-le', 'surrogatepass')
    for i in range(0, len(b), 2):
        h ^= b[i] | (b[i + 1] << 8)
        h = imul(h, 0x01000193)
    return h


STOP = {'a', 'an', 'the', 'and', 'or', 'for', 'of', 'in', 'into', 'to', 'with', 'that', 'must', 'by', 'on', 'my', 'is', 'are',
        'be', 'from', 'as', 'at', 'it', 'something', 'product', 'products', 'item', 'items', 'fictional', 'supplied', 'stay'}


class LocalEmbedder:
    model = 'local-hash'
    simulated = True

    def __init__(self, profile: dict, dims: int = 512):
        self.profile = profile
        self.dims = dims
        self.id = f'local-hash-{dims}'
        self.label = f'SIMULATED local hashed embeddings ({dims} dims) — not a learned model'

    def vec(self, text: str) -> list[float]:
        dims = self.dims
        v = [0.0] * dims

        def add(feature: str, w: float):
            h = fnv(feature)
            v[h % dims] += (-1 if h & 0x80000000 else 1) * w

        toks = [t for t in tokenize(text) if t not in STOP]
        for i, t in enumerate(toks):
            add(f't:{t}', 1)
            if i:
                add(f'b:{toks[i - 1]}_{t}', 0.5)
        for c in concepts_in(self.profile, text):
            add(f'c:{c}', 3)
        n = 0.0
        for x in v:
            n += x * x
        n = math.sqrt(n) or 1
        return [to_fixed(x / n, 6) for x in v]

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.vec(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self.vec(text)


def cosine(a: list[float], b: list[float]) -> float:
    d = na = nb = 0.0
    for x, y in zip(a, b):
        d += x * y
        na += x * x
        nb += y * y
    return d / (math.sqrt(na * nb) or 1)
