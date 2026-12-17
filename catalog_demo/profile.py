"""Retailer profile loading/validation and the profile-derived field lists used everywhere else."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .env import PROFILES_DIR

REQUIRED = ['id', 'retailer', 'catalog', 'commonAttributes', 'categories', 'identifierFields',
            'roles', 'personas', 'visibility', 'discoveryExamples']


def load_profile(profile_id: str | None = None) -> dict:
    profile_id = profile_id or os.environ.get('PROFILE') or 'northwind-outdoor'  # default profile
    d = PROFILES_DIR / profile_id
    file = d / 'profile.json'
    if not file.exists():
        raise FileNotFoundError(f'Retailer profile not found: {file}')
    profile = json.loads(file.read_text(encoding='utf-8'))
    problems = validate_profile(profile)
    if problems:
        raise ValueError(f'Invalid profile {profile_id}:\n - ' + '\n - '.join(problems))
    profile['_dir'] = str(d)
    return profile


def load_synthetic(profile: dict) -> dict:
    return json.loads((Path(profile['_dir']) / profile.get('syntheticDataFile', 'synthetic.json')).read_text(encoding='utf-8'))


def _role(p: dict, role: str) -> dict:
    return p['roles'].get(role) or {}


def validate_profile(p: dict) -> list[str]:
    problems = [f'missing "{k}"' for k in REQUIRED if k not in p]
    if problems:
        return problems
    if not p['retailer'].get('name'):
        problems.append('retailer.name is required')
    if not p['catalog'].get('skuPattern'):
        problems.append('catalog.skuPattern is required')
    ids = set()
    for c in p['categories']:
        if not c.get('id') or not c.get('label'):
            problems.append('every category needs id and label')
        if c.get('id') in ids:
            problems.append(f"duplicate category {c.get('id')}")
        ids.add(c.get('id'))
    for persona in p['personas']:
        if persona['role'] not in p['roles']:
            problems.append(f"persona {persona['id']} references unknown role {persona['role']}")
        if _role(p, persona['role']).get('accountFields') and not persona.get('accountId'):
            problems.append(f"persona {persona['id']} needs accountId")
    if not any(not _role(p, x['role']).get('accountFields') for x in p['personas']):
        problems.append('at least one public persona is required')
    identity = p.get('identity')
    if identity:
        for status, role in (identity.get('statusRoles') or {}).items():
            if role not in p['roles']:
                problems.append(f'identity.statusRoles.{status} references unknown role {role}')
        unmapped = identity.get('unmappedRole')
        if unmapped not in p['roles'] or _role(p, unmapped).get('accountFields'):
            problems.append('identity.unmappedRole must be an existing role without account fields')
        if not (identity.get('claims') or {}).get('accountId'):
            problems.append('identity.claims.accountId is required')
    for f in p['visibility'].get('restrictedFields') or []:
        if f['key'] in p['visibility']['publicProductFields']:
            problems.append(f"restricted field {f['key']} is also listed as public")
    locs = (p.get('fulfillment') or {}).get('locations') or []
    loc_ids = [x.get('id') for x in locs]
    if len(set(loc_ids)) != len(loc_ids) or not all(x.get('id') and x.get('name') for x in locs):
        problems.append('fulfillment.locations need unique id and a name')
    pickup_ids = {x['id'] for x in locs if x.get('pickup')}
    for persona in p['personas']:
        if persona.get('homeStore') and persona['homeStore'] not in pickup_ids:
            problems.append(f"persona {persona['id']} homeStore {persona['homeStore']} is not a pickup location")
    if (p.get('ordering') or {}).get('enabled') and not locs:
        problems.append('ordering.enabled needs fulfillment.locations (a cart reserves stock)')
    return problems


def category_by_id(p: dict, cid: str | None) -> dict | None:
    return next((c for c in p['categories'] if c['id'] == cid), None)


def facet_fields_for(p: dict, category_id: str | None) -> list[dict]:
    """Facet definitions that apply for the current category (adaptive filters)."""
    common = [{'key': a['key'], 'label': a['label'], 'path': a['path']} for a in p['commonAttributes'] if a.get('facet')]
    facets = [{'key': 'category', 'label': 'Category', 'path': 'category'}, *common]
    cat = category_by_id(p, category_id) if category_id else None
    if cat:
        for a in cat['attributes']:
            if a.get('facet') and a.get('type') != 'number':
                facets.append({'key': f"attributes.{a['key']}", 'label': a['label'], 'path': f"attributes.{a['key']}"})
    return facets


def all_facet_paths(p: dict) -> list[str]:
    """All facetable attribute paths across categories (used for index generation)."""
    out = dict.fromkeys(['category', *(a['path'] for a in p['commonAttributes'] if a.get('facet'))])
    for c in p['categories']:
        for a in c['attributes']:
            if a.get('facet') and a.get('type') != 'number':
                out[f"attributes.{a['key']}"] = None
    return list(out)


def search_paths(p: dict) -> list[dict]:
    """Weighted lexical search paths: common + category attributes."""
    m: dict[str, float] = {}
    for a in p['commonAttributes']:
        if a.get('search'):
            m[a['path']] = a['search']
    for c in p['categories']:
        for a in c['attributes']:
            if a.get('search'):
                path = f"attributes.{a['key']}"
                m[path] = max(m.get(path) or 0, a['search'])
    return [{'path': path, 'boost': boost} for path, boost in m.items()]


def autocomplete_paths(p: dict) -> list[str]:
    return [a['path'] for a in p['commonAttributes'] if a.get('autocomplete')]


def public_profile(p: dict) -> dict:
    """Public-safe subset of the profile sent to the browser."""
    rest = {k: v for k, v in p.items() if k not in ('synthetic', '_dir', 'accountData')}
    account = p.get('accountData') or {}
    return {
        **rest,
        'personas': [{'id': x['id'], 'label': x['label'], 'role': x['role'], 'description': x.get('description'),
                      'roleLabel': p['roles'][x['role']]['label'], 'accountFields': bool(p['roles'][x['role']].get('accountFields')),
                      **({'homeStore': x['homeStore']} if x.get('homeStore') else {})}
                     for x in p['personas']],
        'accountDataSource': account.get('sourceSystem'),
        'reorder': account.get('reorder') or None,
    }
