"""
Who is calling, resolved server-side into a persona for access.py.

 - AUTH_MODE=demo (default): the `x-demo-persona` header / `?persona=` picks a profile persona. Not authentication.
 - AUTH_MODE=oidc: `Authorization: Bearer <JWT>` from the identity provider, verified against its JWKS
   (signature, issuer, audience, expiry). Account and role come only from the signed claims, mapped by the
   profile's `identity` section; the demo persona header is ignored. No or invalid token → public persona.
"""
from __future__ import annotations

import asyncio
from typing import Mapping

import jwt

from .access import resolve_persona

AUTH_MODES = ('demo', 'oidc')


class Identity:
    def __init__(self, profile: dict, env: Mapping[str, str], jwks_client=None):
        self.profile = profile
        self.mode = (env.get('AUTH_MODE') or 'demo').lower()
        if self.mode not in AUTH_MODES:
            raise ValueError(f"AUTH_MODE must be one of {', '.join(AUTH_MODES)} (got {self.mode!r})")
        if self.mode != 'oidc':
            return
        self.config = profile.get('identity')
        if not self.config:
            raise ValueError(f"AUTH_MODE=oidc requires an `identity` section in profile {profile['id']}")
        self.issuer = env.get('OIDC_ISSUER')
        self.audience = env.get('OIDC_AUDIENCE')
        jwks_url = env.get('OIDC_JWKS_URL')
        missing = [k for k, v in (('OIDC_ISSUER', self.issuer), ('OIDC_AUDIENCE', self.audience),
                                  ('OIDC_JWKS_URL', jwks_url or jwks_client)) if not v]
        if missing:
            raise ValueError(f"AUTH_MODE=oidc requires {', '.join(missing)}")
        self.algorithms = [a.strip() for a in (env.get('OIDC_ALGORITHMS') or 'RS256').split(',') if a.strip()]
        if any(a.lower() == 'none' or a.upper().startswith('HS') for a in self.algorithms):
            raise ValueError('OIDC_ALGORITHMS must be asymmetric (e.g. RS256, ES256); none and HS* are not allowed')
        self.leeway = int(env.get('OIDC_LEEWAY_S') or 30)
        self.jwks = jwks_client or jwt.PyJWKClient(jwks_url, cache_keys=True, timeout=5)

    @property
    def label(self) -> str:
        return (f'OIDC bearer tokens (issuer {self.issuer})' if self.mode == 'oidc'
                else 'demo persona switch (not authentication)')

    async def resolve(self, headers: Mapping[str, str], query: Mapping[str, str]) -> dict:
        if self.mode == 'demo':
            return resolve_persona(self.profile, headers.get('x-demo-persona') or query.get('persona') or None)
        public = {**resolve_persona(self.profile, None), 'authStatus': 'none'}
        scheme, _, token = (headers.get('authorization') or '').partition(' ')
        if scheme.lower() != 'bearer' or not token.strip():
            return public
        try:
            claims = await asyncio.to_thread(self._verify, token.strip())  # JWKS fetch (cached) is blocking I/O
        except jwt.PyJWTError as err:
            return {**public, 'authStatus': 'invalid', 'authError': type(err).__name__}
        return self.persona_from_claims(claims)

    def _verify(self, token: str) -> dict:
        key = self.jwks.get_signing_key_from_jwt(token).key
        return jwt.decode(token, key, algorithms=self.algorithms, audience=self.audience, issuer=self.issuer,
                          leeway=self.leeway, options={'require': ['exp', 'iss', 'aud', 'sub']})

    def persona_from_claims(self, claims: dict) -> dict:
        names = self.config['claims']
        roles = self.profile['roles']
        account_id = claims.get(names['accountId'])
        account_id = account_id if isinstance(account_id, str) and account_id else None
        status = claims.get(names['status']) if names.get('status') else None
        role = (self.config.get('statusRoles') or {}).get(status) if isinstance(status, str) else None
        if role not in roles or (roles[role].get('accountFields') and not account_id):
            role = self.config['unmappedRole']
        label = claims.get(names.get('name') or 'name') or account_id or claims['sub']
        return {'id': f"oidc:{claims['sub']}", 'label': str(label), 'role': role, 'accountId': account_id,
                'subject': claims['sub'], 'authStatus': 'verified'}


def create_identity(profile: dict, env: Mapping[str, str], jwks_client=None) -> Identity:
    return Identity(profile, env, jwks_client)
