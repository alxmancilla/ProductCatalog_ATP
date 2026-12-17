"""
Merchandising: business users change search without a developer, a re-index or a deploy.

 - Synonyms are documents in the `synonyms` collection. The Atlas Search index reads that collection through its
   synonym mapping, so a new group ("flashlight" = "headlamp") changes results within seconds.
 - Pins are rule documents in `search_rules`, one per normalised query. The keyword query adds a constant-score clause
   for the pinned product ids (pipelines.search_operator), so they lead the results while filters still apply.

The in-memory synonym list (used by mock-mode scoring and by the "Narrow down" suggestions) is kept in step.
"""
from __future__ import annotations

import re
import uuid

from .text import norm

MERCH_PATHS = {'/api/merch/synonyms/add', '/api/merch/synonyms/remove', '/api/merch/pin', '/api/merch/unpin'}
_TERM = re.compile(r"^[\w][\w .'&/-]{0,39}$", re.UNICODE)


def rule_key(q: str) -> str:
    """Queries that differ only in case, accents or spacing share one rule."""
    return re.sub(r'\s+', ' ', norm(q or '')).strip()


def parse_terms(text: str) -> tuple[list[str], str | None]:
    terms = list(dict.fromkeys(t.strip().lower() for t in re.split(r'[,;\n]', text or '') if t.strip()))
    if len(terms) < 2:
        return [], 'Enter at least two terms separated by commas (e.g. "flashlight, headlamp").'
    if len(terms) > 10:
        return [], 'At most 10 terms per synonym group.'
    bad = [t for t in terms if not _TERM.match(t)]
    if bad:
        return [], f'Not a valid term: {bad[0]!r} (letters, digits, spaces; up to 40 characters).'
    return terms, None


class MerchService:
    def __init__(self, profile: dict, engine):
        self.profile, self.engine = profile, engine

    async def sync_profile(self) -> None:
        """Make the in-memory synonym groups match the collection (also run at startup)."""
        self.profile['synonyms'] = [d['synonyms'] for d in await self.engine.list_synonyms() if d.get('mappingType') == 'equivalent']

    async def state(self) -> dict:
        rules = await self.engine.list_search_rules()
        titles = {}
        for pid in {p for r in rules for p in r['pins']}:
            fam = await self.engine.family_with_offers(pid, None)
            if fam['items']:
                titles[pid] = fam['items'][0].get('title') or fam['items'][0].get('name')
        return {'synonyms': await self.engine.list_synonyms(),
                'rules': [{**r, 'pinned': [{'productId': p, 'title': titles.get(p, p)} for p in r['pins']]} for r in rules],
                'collections': {'synonyms': 'synonyms (read by the Atlas Search synonym mapping)', 'rules': 'search_rules'}}

    async def add_synonym(self, text: str) -> dict:
        terms, err = parse_terms(text)
        if err:
            return {'ok': False, 'message': err}
        doc = {'_id': f'merch-{uuid.uuid4().hex[:8]}', 'mappingType': 'equivalent', 'synonyms': terms}
        await self.engine.add_synonym(doc)
        await self.sync_profile()
        return {'ok': True, 'message': f"Synonym group added: {' = '.join(terms)}. Search again: the index reads the synonyms "
                                       'collection itself (a few seconds on Atlas; immediately in mock mode).',
                'operation': {'insertOne': {'collection': 'synonyms', 'document': doc}}}

    async def remove_synonym(self, syn_id: str) -> dict:
        ok = await self.engine.delete_synonym(syn_id)
        await self.sync_profile()
        return {'ok': ok, 'message': 'Synonym group removed.' if ok else 'No such synonym group.',
                'operation': {'deleteOne': {'collection': 'synonyms', 'filter': {'_id': syn_id}}}}

    async def pin(self, q: str, product_id: str, pin: bool = True) -> dict:
        key = rule_key(q)
        if not key:
            return {'ok': False, 'message': 'Pins belong to a search query: search first, then pin.'}
        if pin and not (await self.engine.family_with_offers(product_id, None))['items']:
            return {'ok': False, 'message': f'Unknown product {product_id}.'}
        rule = await self.engine.get_search_rule(key) or {'pins': []}
        pins = [p for p in rule['pins'] if p != product_id]
        if pin:
            pins = [product_id, *pins][:10]
        await self.engine.set_search_rule(key, q.strip(), pins)
        return {'ok': True, 'pins': pins,
                'message': (f'Pinned to the top for “{q.strip()}”.' if pin else f'Unpinned from “{q.strip()}”.') +
                           ' The rule is a document in search_rules, read on each search.',
                'operation': {'replaceOne' if pins else 'deleteOne': {'collection': 'search_rules', 'filter': {'_id': key},
                                                                       **({'replacement': {'_id': key, 'pins': pins}} if pins else {})}}}
