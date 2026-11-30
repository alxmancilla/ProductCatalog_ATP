"""
Server-side visibility rules driven by the retailer profile.
The browser never receives restricted values unless the persona's role allows it.
The persona is either a demo persona (AUTH_MODE=demo) or one built from a verified OIDC token (identity.py).
"""
from __future__ import annotations


def resolve_persona(profile: dict, persona: str | dict | None) -> dict:
    """A resolved persona (dict, e.g. from a verified token) as-is; otherwise a demo persona id, defaulting to public."""
    if isinstance(persona, dict):
        return persona
    found = next((p for p in profile['personas'] if p['id'] == persona), None)
    return found or next(p for p in profile['personas'] if not (profile['roles'].get(p['role']) or {}).get('accountFields'))


def can_see_account_fields(profile: dict, persona: dict) -> bool:
    return bool((profile['roles'].get(persona['role']) or {}).get('accountFields'))


def public_projection(profile: dict) -> dict:
    """MongoDB projection for public product content (also used in Atlas pipelines)."""
    return {f: 1 for f in profile['visibility']['publicProductFields']}


def pick_public(profile: dict, doc: dict) -> dict:
    return {f: doc[f] for f in profile['visibility']['publicProductFields'] if f in doc}


def shape_product(profile: dict, doc: dict, persona: dict, offer: dict | None) -> dict:
    """
    Shape one product for a persona: public fields + only the configured restricted fields when allowed.
    `restricted` describes what exists (labels only), so the UI can explain gating without seeing values.
    """
    allowed = can_see_account_fields(profile, persona)
    product = pick_public(profile, doc)
    restricted_defs = profile['visibility']['restrictedFields']
    restricted = [{'key': f['key'], 'label': f['label'], 'format': f.get('format'), 'explanation': f.get('explanation'),
                   'visible': allowed and bool(offer)} for f in restricted_defs]
    if allowed and offer:
        product['account'] = {'accountId': persona['accountId'], 'currency': offer.get('currency')}
        for f in restricted_defs:
            if f['key'] in offer:
                product['account'][f['key']] = offer[f['key']]
    return {**product, 'restricted': restricted}


def access_summary(profile: dict, persona: dict) -> dict:
    allowed = can_see_account_fields(profile, persona)
    labels = ', '.join(f['label'] for f in profile['visibility']['restrictedFields'])
    verified = persona.get('authStatus') == 'verified'
    return {
        'persona': {'id': persona['id'], 'label': persona['label'], 'role': persona['role'],
                    'roleLabel': profile['roles'][persona['role']]['label'], 'authStatus': persona.get('authStatus') or 'demo'},
        'restrictedFieldsVisible': allowed,
        'note': ((f"Showing configured account fields for verified account {persona.get('accountId')}." if verified else
                  f"Showing configured account fields for demo account {persona.get('accountId')}. Demo persona switch — not real authentication.")
                 if allowed else f'Restricted fields ({labels}) are not returned for this persona.'),
    }
