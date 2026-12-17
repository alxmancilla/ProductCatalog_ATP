"""Atlas Search / Vector Search index definitions and aggregation pipeline builders, generated from the profile."""
from __future__ import annotations

import hashlib
import os

from .access import public_projection
from .fusion import COLLAPSE as COLLAPSE_OVERFETCH
from .jsutil import js_json
from .profile import all_facet_paths, autocomplete_paths, facet_fields_for, search_paths

# Base names; deployed indexes are versioned as `<base>_<definitionHash>` (see scripts/create_indexes.py).
SEARCH_INDEX_BASE = os.environ.get('ATLAS_SEARCH_INDEX') or 'catalog_search'
VECTOR_INDEX_BASE = os.environ.get('ATLAS_VECTOR_INDEX') or 'catalog_vector'
FAMILY_SEARCH_INDEX_BASE = os.environ.get('ATLAS_FAMILY_SEARCH_INDEX') or 'catalog_family_search'
# Active index names used by every query builder. The Atlas engine sets these from the
# `catalog_meta` pointer document (blue/green cutover); mock mode keeps the base names.
INDEX = {'search': SEARCH_INDEX_BASE, 'vector': VECTOR_INDEX_BASE, 'familySearch': FAMILY_SEARCH_INDEX_BASE}


def set_active_indexes(search: str | None = None, vector: str | None = None, familySearch: str | None = None, **_) -> None:
    if search:
        INDEX['search'] = search
    if vector:
        INDEX['vector'] = vector
    if familySearch:
        INDEX['familySearch'] = familySearch


def versioned_index_name(base: str, definition: dict) -> str:
    """Content-addressed index name: same definition → same name."""
    return f"{base}_{hashlib.sha1(js_json(definition).encode('utf-8')).hexdigest()[:8]}"


SYNONYM_MAPPING = 'catalog_synonyms'
# Typo tolerance for keyword search and autocomplete: one edit, first character must match.
FUZZY = {'maxEdits': 1, 'prefixLength': 1}

# ----------------------------- index definitions -----------------------------

STD = 'lucene.standard'
AC = {'type': 'autocomplete', 'tokenization': 'edgeGram', 'minGrams': 2, 'maxGrams': 15, 'foldDiacritics': True}


def search_index_definition(profile: dict) -> dict:
    """Atlas Search index generated from the profile: lexical + autocomplete + token (facet/exact) mappings."""
    fields: dict = {}

    def add(path: str, d: dict):
        head, *rest = path.split('.')
        if rest:
            if head not in fields:
                fields[head] = {'type': 'document', 'dynamic': False, 'fields': {}}
            f = fields[head]['fields']
            sub = '.'.join(rest)
            f[sub] = [*(f.get(sub) or []), d]
        else:
            fields[head] = [*(fields[head] if isinstance(fields.get(head), list) else []), d]

    for sp in search_paths(profile):
        add(sp['path'], {'type': 'string', 'analyzer': STD})
    for path in autocomplete_paths(profile):
        add(path, AC)
    for path in all_facet_paths(profile):
        add(path, {'type': 'token'})
    for fid in profile['identifierFields']:
        add(fid, {'type': 'token'})
        add(fid, {**AC, 'tokenization': 'edgeGram', 'minGrams': 3})
    add('status', {'type': 'token'})
    add('title', {'type': 'token'})  # browse sort by the shopper-facing title

    def tidy(obj: dict) -> dict:  # collapse single-definition arrays for readability
        return {k: (v[0] if len(v) == 1 else v) if isinstance(v, list) else {**v, 'fields': tidy(v['fields'])}
                for k, v in obj.items()}

    return {
        'analyzer': STD,
        'searchAnalyzer': STD,
        'mappings': {'dynamic': False, 'fields': tidy(fields)},
        'synonyms': [{'name': SYNONYM_MAPPING, 'analyzer': STD, 'source': {'collection': 'synonyms'}}],
    }


# Vector quantization (VECTOR_QUANTIZATION=scalar|binary|none, default scalar): Atlas keeps int8
# vectors in the HNSW graph (~4x less search-node RAM) and full-fidelity vectors on disk. Recall
# loss is small, and the rerank stage restores precision at the top of the list.
VECTOR_QUANTIZATION = (os.environ.get('VECTOR_QUANTIZATION') or 'scalar').lower()


# EMBEDDING_MODE: `app` = the app embeds documents and queries with Voyage and stores `embedding`
# (`vector` index); `atlas` = Automated Embedding: Atlas embeds `embeddingText` itself (`autoEmbed`
# index) and queries send text. The active index's mode is recorded in the blue/green pointer.
EMBEDDING_MODE = (os.environ.get('EMBEDDING_MODE') or 'app').lower()
EMBEDDING_TEXT_FIELD = 'embeddingText'


def vector_index_definition(profile: dict, dims: int, quantization: str = VECTOR_QUANTIZATION, mode: str = EMBEDDING_MODE,
                            model: str | None = None) -> dict:
    filters = [{'type': 'filter', 'path': p} for p in profile['vectorFilterFields']]
    if mode == 'atlas':
        return {'fields': [
            {'type': 'autoEmbed', 'modality': 'text', 'path': EMBEDDING_TEXT_FIELD,
             'model': model or os.environ.get('VOYAGE_MODEL') or 'voyage-4', 'numDimensions': dims, 'similarity': 'cosine',
             'quantization': 'float' if quantization == 'none' else quantization},
            *filters,
        ]}
    return {
        'fields': [
            {'type': 'vector', 'path': 'embedding', 'numDimensions': dims, 'similarity': 'cosine',
             **({'quantization': quantization} if quantization != 'none' else {})},
            *filters,
        ],
    }


def synonym_docs(profile: dict) -> list[dict]:
    """Atlas Search synonyms collection documents (equivalent mappings)."""
    return [{'_id': f'syn-{i + 1}', 'mappingType': 'equivalent', 'synonyms': s} for i, s in enumerate(profile.get('synonyms') or [])]


# ------------------------------- query builders ------------------------------

def _search_filter_clauses(category: str | None, filters: dict | None) -> list[dict]:
    """filters: {"attributes.dosageForm": ["Tablet"], "handlingFlags": ["Unit dose"], ...}"""
    clauses: list[dict] = [{'equals': {'path': 'status', 'value': 'active'}}]
    if category:
        clauses.append({'equals': {'path': 'category', 'value': category}})
    for path, values in (filters or {}).items():
        if not values:
            continue
        clauses.append({'equals': {'path': path, 'value': values[0]}} if len(values) == 1
                       else {'compound': {'should': [{'equals': {'path': path, 'value': v}} for v in values], 'minimumShouldMatch': 1}})
    return clauses


PIN_SCORE = 1000  # far above any text score, so pinned products lead; filters still decide what may appear


def search_operator(profile: dict, q: str | None = None, category: str | None = None, filters: dict | None = None,
                    pins: list[str] | None = None, **_) -> dict:
    flt = _search_filter_clauses(category, filters)
    if not (q or '').strip():
        return {'compound': {'filter': flt}}
    paths = search_paths(profile)
    # One text clause per boost tier (not per field) keeps the compound query small.
    tiers: dict = {}
    for sp in paths:
        tiers.setdefault(sp['boost'], []).append(sp['path'])
    should = [{'text': {'query': q, 'path': ps[0] if len(ps) == 1 else ps, 'synonyms': SYNONYM_MAPPING, 'score': {'boost': {'value': boost}}}}
              for boost, ps in sorted(tiers.items(), key=lambda t: -t[0])]
    should.append({'phrase': {'query': q, 'path': [x['path'] for x in paths if x['boost'] >= 2], 'slop': 1, 'score': {'boost': {'value': 4}}}})
    should.append({'text': {'query': q, 'path': ['name', 'description'], 'fuzzy': FUZZY, 'score': {'boost': {'value': 0.5}}}})
    should.append({'autocomplete': {'query': q, 'path': 'name', 'score': {'boost': {'value': 2}}}})
    if pins:  # merchandiser pins for this query (search_rules): a constant-score clause on the product id
        should.append({'in': {'path': 'productId', 'value': list(pins), 'score': {'constant': {'value': PIN_SCORE}}}})
    return {'compound': {'should': should, 'minimumShouldMatch': 1, 'filter': flt}}


def facet_defs(profile: dict, category: str | None) -> list[dict]:
    return facet_fields_for(profile, category)


def _filter_match_expr(filters: dict | None) -> dict | None:
    """Number of active filters a variant satisfies (array-aware), used to pick the card's variant."""
    terms = []
    for path, values in (filters or {}).items():
        if values:
            field = f'${path}'
            as_array = {'$cond': [{'$isArray': field}, field, [field]]}
            terms.append({'$cond': [{'$gt': [{'$size': {'$setIntersection': [as_array, list(values)]}}, 0]}, 1, 0]})
    return {'$add': terms} if terms else None


def family_variant_lookup(profile: dict, filters: dict | None = None, products_collection: str = 'products') -> dict:
    """
    For each family on the page, the variant shown on its card: the active SKU matching the most active
    filters (a family matches a filter when ANY variant does), ties broken by SKU. Served by {productId, _id}.
    """
    key = (profile.get('search') or {}).get('collapseField')
    match_expr = _filter_match_expr(filters)
    return {'$lookup': {
        'from': products_collection, 'localField': '_id', 'foreignField': key, 'as': 'variant',
        'pipeline': [
            {'$match': {'status': 'active'}},
            *([{'$addFields': {'_filterMatches': match_expr}}, {'$sort': {'_filterMatches': -1, '_id': 1}}] if match_expr
              else [{'$sort': {'_id': 1}}]),
            {'$limit': 1},
            {'$project': public_projection(profile)},
        ],
    }}


def keyword_pipeline(profile: dict, q: str | None = None, category: str | None = None, filters: dict | None = None,
                     page: int = 1, page_size: int = 24, after: str | None = None, pins: list[str] | None = None, **_) -> list[dict]:
    """
    Results + facet counts + total in ONE round trip: $search with the facet collector, then
    $facet splits the page of documents from $$SEARCH_META (facet buckets + count).

    With a collapseField (e.g. productId) this runs on `product_families` (one document per family, see
    families.py), so totals, facet counts and paging are per family with no grouping window. Pages use
    $skip, or `after` (a searchSequenceToken from the previous page) for cursor paging via searchAfter.
    """
    defs = facet_defs(profile, category)
    facets = {f'f{i}': {'type': 'string', 'path': d['path'], 'numBuckets': 25} for i, d in enumerate(defs)}
    key = (profile.get('search') or {}).get('collapseField')
    page_stages = [{'$limit': page_size}] if after else [{'$skip': (page - 1) * page_size}, {'$limit': page_size}]
    if key:
        docs = [
            *page_stages,
            family_variant_lookup(profile, filters),
            {'$unwind': '$variant'},
            {'$replaceWith': {'$mergeObjects': ['$variant', {'score': '$score', 'pageToken': '$pageToken', 'variantCount': '$variantCount',
                                                             'variantManufacturers': '$variantManufacturers'}]}},
        ]
    else:
        docs = [*page_stages, {'$project': {**public_projection(profile), 'score': 1, 'pageToken': 1}}]
    return [
        {'$search': {
            'index': INDEX['familySearch'] if key else INDEX['search'],
            'facet': {'operator': search_operator(profile, q=q, category=category, filters=filters, pins=pins), 'facets': facets},
            # lowerBound is exact up to 1,000 matches and approximate above — cheaper than an exact total.
            'count': {'type': 'lowerBound', 'threshold': 1000},
            **({} if q else {'sort': {'title': 1}}),
            **({'searchAfter': after} if after else {}),
        }},
        {'$addFields': {'score': {'$meta': 'searchScore'}, 'pageToken': {'$meta': 'searchSequenceToken'}}},
        {'$facet': {
            'docs': docs,
            'meta': [{'$replaceWith': '$$SEARCH_META'}, {'$limit': 1}],
        }},
    ]


def family_best_variants_pipeline(profile: dict, q: str, family_ids: list[str], category: str | None = None,
                                  filters: dict | None = None) -> list[dict]:
    """
    Second step of keyword search (only when there is a query): the most relevant active SKU of each family
    on the current page. Same operator as the SKU-level search, restricted with `in` to the page's families
    (≤ page size), so it never scans beyond them. Families with no SKU matching every filter keep the
    variant chosen by family_variant_lookup().
    """
    key = (profile.get('search') or {}).get('collapseField')
    op = search_operator(profile, q=q, category=category, filters=filters)
    op['compound']['filter'] = [*op['compound']['filter'], {'in': {'path': key, 'value': list(family_ids)}}]
    return [
        {'$search': {'index': INDEX['search'], **op}},
        {'$limit': 400},
        {'$group': {'_id': f'${key}', 'variant': {'$first': '$$ROOT'}}},
        {'$replaceWith': '$variant'},
        {'$project': public_projection(profile)},
    ]


def intent_operator(intents: list[dict], category: str | None = None, filters: dict | None = None, **_) -> dict:
    """
    Structured-intent retrieval: products carrying the attribute values recognised in the query
    (e.g. "bulk bottles" → Package type = Bottle, Handling = Bulk pack) rank by how many they match.
    Exact `equals` on token fields — a soft ranking signal for hybrid search, not a filter.
    """
    return {'compound': {
        'should': [{'equals': {'path': i['path'], 'value': i['value']}} for i in intents],
        'minimumShouldMatch': 1,
        'filter': _search_filter_clauses(category, filters),
    }}


def intent_results_pipeline(profile: dict, intents: list[dict], limit: int = 12, category: str | None = None,
                            filters: dict | None = None, **_) -> list[dict]:
    return [
        {'$search': {'index': INDEX['search'], **intent_operator(intents, category, filters)}},
        {'$limit': limit},
        {'$project': {**public_projection(profile), 'score': {'$meta': 'searchScore'}}},
    ]


def keyword_results_pipeline(profile: dict, q: str | None = None, category: str | None = None, filters: dict | None = None,
                             limit: int = 12, **_) -> list[dict]:
    """Results-only lexical retrieval (no facet collector, no count) — used by RAG / hybrid retrieval."""
    return [
        {'$search': {'index': INDEX['search'], **search_operator(profile, q=q, category=category, filters=filters)}},
        {'$limit': limit},
        {'$project': {**public_projection(profile), 'score': {'$meta': 'searchScore'}}},
    ]


def autocomplete_pipeline(profile: dict, q: str) -> list[dict]:
    return [
        {'$search': {'index': INDEX['search'], 'compound': {
            'should': [
                *({'autocomplete': {'query': q, 'path': p, 'fuzzy': FUZZY}} for p in autocomplete_paths(profile)),
                *({'autocomplete': {'query': q, 'path': p, 'score': {'boost': {'value': 5}}}} for p in profile['identifierFields']),
            ],
            'minimumShouldMatch': 1,
            'filter': [{'equals': {'path': 'status', 'value': 'active'}}],
        }}},
        {'$limit': 8},
        {'$project': {'_id': 0, 'sku': 1, 'name': 1, 'category': 1, 'manufacturer': 1, 'score': {'$meta': 'searchScore'}}},
    ]


def vector_filter(profile: dict, category: str | None = None, filters: dict | None = None, **_) -> dict:
    and_: list[dict] = [{'status': {'$eq': 'active'}}]
    if category:
        and_.append({'category': {'$eq': category}})
    for path, values in (filters or {}).items():
        if not values:
            continue
        if path not in profile['vectorFilterFields']:
            continue  # only indexed filter fields are allowed
        and_.append({path: {'$eq': values[0]}} if len(values) == 1 else {path: {'$in': values}})
    return and_[0] if len(and_) == 1 else {'$and': and_}


def vector_search_stage(profile: dict, query_vector, limit: int = 12, plan: dict | None = None,
                        category: str | None = None, filters: dict | None = None, **_) -> dict:
    """
    $vectorSearch stage. plan.exact → ENN (exhaustive, used for highly selective pre-filters);
    otherwise ANN with numCandidates = plan.candidateFactor × limit (default 20×, capped at 10,000).
    `query_vector` is a list of floats (app-side embeddings) or, with Automated Embedding, the query TEXT,
    which Atlas embeds with the index's model.
    """
    plan = plan or {}
    query = ({'path': EMBEDDING_TEXT_FIELD, 'query': query_vector} if isinstance(query_vector, str)
             else {'path': 'embedding', 'queryVector': query_vector})
    base = {'index': INDEX['vector'], **query, 'limit': limit, 'filter': vector_filter(profile, category, filters)}
    if plan.get('exact'):
        return {'$vectorSearch': {**base, 'exact': True}}
    return {'$vectorSearch': {**base, 'numCandidates': min(10000, max(limit, limit * (plan.get('candidateFactor') or 20)))}}


def _collapse_stages(profile: dict, limit: int) -> list[dict]:
    """
    Collapse near-duplicates (same `collapseField`, e.g. identical item from several labelers):
    keep the best-scoring document per key and report how many variants were folded in.
    Input must already be in score order with `score` set.
    """
    key = (profile.get('search') or {}).get('collapseField')
    if not key:
        return [{'$limit': limit}]
    return [
        {'$group': {'_id': f'${key}', 'top': {'$first': '$$ROOT'}, 'variantCount': {'$sum': 1}, 'variantManufacturers': {'$addToSet': '$manufacturer'}}},
        {'$sort': {'top.score': -1, '_id': 1}},
        {'$limit': limit},
        {'$replaceWith': {'$mergeObjects': ['$top', {'variantCount': '$variantCount', 'variantManufacturers': '$variantManufacturers'}]}},
    ]


def _shape_stage(profile: dict, **extra) -> dict:
    return {'$project': {**public_projection(profile), 'score': 1, 'variantCount': 1, 'variantManufacturers': 1, **extra}}


def vector_pipeline(profile: dict, query_vector=None, limit: int = 12, plan: dict | None = None,
                    category: str | None = None, filters: dict | None = None, **_) -> list[dict]:
    collapse = bool((profile.get('search') or {}).get('collapseField'))
    fetch = min(limit * COLLAPSE_OVERFETCH, 10000) if collapse else limit
    return [
        vector_search_stage(profile, query_vector, fetch, plan, category, filters),
        {'$addFields': {'score': {'$meta': 'vectorSearchScore'}}},
        *_collapse_stages(profile, limit),
        _shape_stage(profile),
    ]


def rank_fusion_pipeline(profile: dict, q: str | None = None, query_vector=None, lexical_query: str | None = None,
                         category: str | None = None, filters: dict | None = None, limit: int = 6, plan: dict | None = None,
                         weights: dict | None = None, intents: list[dict] | None = None, **_) -> list[dict]:
    """
    Server-side hybrid retrieval with $rankFusion (MongoDB 8.0+): vector + lexical in ONE round trip.
    Input pipelines may not contain $project; shaping/collapsing happens after fusion.
    The lexical branch receives the content words of the question (see keywordify) so
    natural-language filler words don't produce noisy OR matches.
    """
    lexical_query = q if lexical_query is None else lexical_query
    weights = weights or {'vector': 1, 'keyword': 1}
    intents = intents or []
    collapse = bool((profile.get('search') or {}).get('collapseField'))
    per_pipeline = limit * (COLLAPSE_OVERFETCH if collapse else 2)
    pipelines = {
        'vector': [vector_search_stage(profile, query_vector, per_pipeline, plan or {}, category, filters)],
        'keyword': [{'$search': {'index': INDEX['search'], **search_operator(profile, q=lexical_query, category=category, filters=filters)}},
                    {'$limit': per_pipeline}],
    }
    if intents:
        pipelines['attributes'] = [{'$search': {'index': INDEX['search'], **intent_operator(intents, category, filters)}},
                                   {'$limit': per_pipeline}]
    return [
        {'$rankFusion': {
            'input': {'pipelines': pipelines},
            'combination': {'weights': weights if intents else {'vector': weights.get('vector'), 'keyword': weights.get('keyword')}},
            'scoreDetails': True,
        }},
        {'$addFields': {'score': {'$meta': 'score'}, 'scoreDetails': {'$meta': 'scoreDetails'}}},
        *_collapse_stages(profile, limit),
        _shape_stage(profile, scoreDetails=1),
    ]


def identifier_query(profile: dict, id_: str | dict) -> dict:
    """
    Exact identifier lookup: a plain indexed equality query, intentionally not a relevance query.
    `_id` is the SKU, so SKU lookups use the built-in _id index; each other identifier has its own
    B-tree index (every $or branch must be indexed to avoid a collection scan).
    `id_` is one value for every field, or a {field: value} map (each identifier normalised its own way).
    """
    value = (lambda f: id_[f]) if isinstance(id_, dict) else (lambda f: id_)
    return {'$or': [{('_id' if f == 'sku' else f): value(f)} for f in profile['identifierFields']], 'status': 'active'}


def family_pipeline(profile: dict, product_id: str, account_id: str | None = None, offers_collection: str = 'offers') -> list[dict]:
    """
    Family page in ONE round trip: all active SKUs of a productId (served by {productId, _id}) and, for
    an entitled account, each SKU's offer via $lookup (served by offers {accountId, sku}).
    """
    lookup = [{'$lookup': {
        'from': offers_collection,
        'localField': 'sku',
        'foreignField': 'sku',
        'pipeline': [{'$match': {'accountId': account_id}}, {'$limit': 1}],
        'as': 'offer',
    }}] if account_id else []
    return [
        {'$match': {'productId': product_id, 'status': 'active'}},
        {'$sort': {'_id': 1}},
        {'$limit': 200},
        {'$project': public_projection(profile)},
        *lookup,
    ]


def product_indexes(profile: dict) -> list[dict]:
    """B-tree indexes on `products`, derived from the profile."""
    ext = ((profile.get('sourceOfRecord') or {}).get('externalId') or {}).get('field')
    out = []
    for f in profile['identifierFields']:
        if f == 'sku':
            continue
        if f == 'productId':
            # Family page: equality on productId + sort by _id served by one index (no in-memory SORT).
            out.append({'key': {'productId': 1, '_id': 1}, 'name': 'productId_id'})
        else:
            ndc = (profile['catalog'].get('ndc') or {}).get('field')
            # NDC: unique among products that have one (a SAP-created item may not have it yet). Sparse, not partial:
            # the planner uses a sparse index for equality lookups, but can't prove `ndc: "…"` matches a $type filter.
            extra = ({'unique': True} if f == ext else {'unique': True, 'sparse': True} if f == ndc else {})
            out.append({'key': {f: 1}, 'name': f, **extra})
    out.append({'key': {'status': 1, 'category': 1}, 'name': 'status_category'})
    return out


def category_counts_pipeline() -> list[dict]:
    return [{'$match': {'status': 'active'}}, {'$group': {'_id': '$category', 'count': {'$sum': 1}}}, {'$sort': {'_id': 1}}]
