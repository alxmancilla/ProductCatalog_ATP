"""Text normalization, tokenization and the text that is embedded for each product."""
from __future__ import annotations

import hashlib
import re
import unicodedata

from .jsutil import js_str


def norm(s) -> str:
    s = '' if s is None else js_str(s)
    s = unicodedata.normalize('NFKD', s.lower())
    return re.sub(r'[\u0300-\u036f]', '', s)


_ES = re.compile(r'(ch|sh|x|ss)es$')


def stem(t: str) -> str:
    if len(t) > 4 and t.endswith('ies'):
        return t[:-3] + 'y'
    if len(t) > 3 and t.endswith('es') and _ES.search(t):
        return t[:-2]
    if len(t) > 3 and t.endswith('s') and not t.endswith('ss'):
        return t[:-1]
    return t


_SPLIT = re.compile(r'[^a-z0-9.%]+')
_DOTS = re.compile(r'^\.+|\.+$')


def tokenize(s) -> list[str]:
    out = []
    for t in _SPLIT.split(norm(s)):
        t = _DOTS.sub('', t)
        if t:
            out.append(stem(t))
    return out


def flatten_attributes(attrs: dict | None = None) -> str:
    """Values from a product used for lexical search and embeddings."""
    return '; '.join(f'{k}: {js_str(v)}' for k, v in (attrs or {}).items())


def embedding_text(profile: dict, doc: dict) -> str:
    """
    Text that is embedded for each product. Built only from public catalog content, so
    restricted (account-specific) data never leaks into vectors.
    Profile `embedding.leadAttributes` are placed FIRST (e.g. packaging/presentation) so that the
    shopper-relevant format signal is not drowned out by product names; `embedding.flagPhrases`
    render handling flags as plain-language catalog copy.
    """
    cat = next((c for c in profile['categories'] if c['id'] == doc.get('category')), None)
    labels = {a['key']: a['label'] for a in (cat or {}).get('attributes', [])}
    emb = profile.get('embedding') or {}
    lead = emb.get('leadAttributes') or []
    attrs = doc.get('attributes') or {}
    lead_text = '. '.join(f'{labels.get(k, k)}: {js_str(attrs[k])}' for k in lead if k in attrs)
    rest = '. '.join(f'{labels.get(k, k)}: {js_str(v)}' for k, v in attrs.items() if k not in lead)
    phrases = emb.get('flagPhrases') or {}
    handling = [phrases.get(f) or f for f in doc.get('handlingFlags') or []]
    parts = [
        lead_text,
        f"Handling: {'; '.join(handling)}" if handling else '',
        f"Product: {js_str(doc.get('name'))}",
        f"Category: {(cat or {}).get('label') or doc.get('category')}",
        doc.get('brandGenericDesignation') and f"Type: {doc['brandGenericDesignation']}",
        doc.get('activeIngredient') and f"Generic name: {doc['activeIngredient']}",
        doc.get('therapeuticClass') and f"Therapeutic class: {doc['therapeuticClass']}",
        doc.get('storageCondition') and f"Storage: {doc['storageCondition']}",
        doc.get('hazmat') == 'Yes' and 'Hazmat: hazardous material shipping rules apply',
        rest,
        doc.get('description'),
    ]
    return '. '.join(p for p in parts if p)


QUERY_STOP = {'a', 'an', 'the', 'and', 'or', 'for', 'of', 'in', 'into', 'to', 'with', 'that', 'this', 'these', 'those',
              'do', 'does', 'did', 'you', 'your', 'we', 'i', 'me', 'my', 'our', 'is', 'are', 'be', 'it', 'its', 'can', 'could', 'would', 'should',
              'what', 'which', 'who', 'how', 'where', 'when', 'any', 'some', 'have', 'has', 'carry', 'sell', 'stock', 'offer', 'available',
              'there', 'please', 'show', 'find', 'need', 'looking', 'want', 'come', 'comes', 'on', 'at', 'by', 'from', 'as', 'about', 'they', 'them'}


def keywordify(q) -> str:
    """Reduce a natural-language question to content words for the lexical branch of hybrid retrieval."""
    s = re.sub(r'[^a-z0-9%.\- ]+', ' ', js_str(q).lower())
    words = [w for w in re.split(r'\s+', s) if w and w not in QUERY_STOP]
    return ' '.join(words) or js_str(q)


def sha1(s: str) -> str:
    return hashlib.sha1(s.encode('utf-8')).hexdigest()[:16]


def expand_synonyms(profile: dict, query) -> list[str]:
    """Expand a query with profile synonym groups (mirrors the Atlas Search synonyms collection)."""
    q = f' {norm(query)} '
    extra: list[str] = []
    for group in profile.get('synonyms') or []:
        if any(f' {norm(t)} ' in q or f' {norm(t)}' in q for t in group):
            extra.extend(group)
    return extra


def concepts_in(profile: dict, text) -> list[str]:
    """Profile concept hints present in text (used by the simulated embedder and for explanations)."""
    t = ' ' + re.sub(r'[^a-z0-9%.\-]+', ' ', norm(text)) + ' '
    return [h['concept'] for h in profile.get('semanticHints') or [] if any(f' {norm(term)}' in t for term in h['terms'])]
