"""
Optional RAG step: retrieve catalog products (Atlas Search + Atlas Vector Search, fused with
reciprocal-rank fusion), then ask an LLM to answer ONLY from the retrieved public catalog content,
citing SKUs. Citations are verified against the retrieved set.

Generation providers (env):
  LLM_PROVIDER=openai     OPENAI_API_KEY, LLM_MODEL   (Responses API; LLM_API=chat for Chat Completions)
  LLM_PROVIDER=anthropic  ANTHROPIC_API_KEY, LLM_MODEL (Messages API)
  Through an AI gateway:  LLM_GATEWAY_URL (requests go to <gateway>/<provider>/v1) + AI_GATEWAY_API_KEY
  (unset)                 SIMULATED template answer — no LLM is called; labeled in the UI/API.
Restricted/account fields (price, stock) are never placed in the prompt.
"""
from __future__ import annotations

import os
import re
import time
from typing import Mapping

import httpx

from .fusion import fuse  # noqa: F401  (re-exported)
from .jsutil import js_str, uniq


class Generator:
    def __init__(self, label: str, call):
        self.label = label
        self._call = call

    async def generate(self, prompt: dict) -> str:
        return await self._call(prompt)


async def _post_json(url: str, headers: dict, body: dict, provider: str) -> dict:
    """POST with temperature 0; if the model rejects `temperature` (e.g. reasoning models), retry once without it."""
    async with httpx.AsyncClient(timeout=120) as c:
        res = await c.post(url, headers=headers, json=body)
        if res.status_code == 400 and 'temperature' in res.text and 'temperature' in body:
            res = await c.post(url, headers=headers, json={k: v for k, v in body.items() if k != 'temperature'})
    if res.status_code >= 400:
        raise RuntimeError(f'{provider} request failed: {res.status_code} {res.text}')
    return res.json()


def _base_url(env: Mapping[str, str], provider: str, own_var: str, default: str) -> str:
    """LLM_BASE_URL (explicit) > LLM_GATEWAY_URL + /<provider>/v1 > provider variable > the provider's public API.
    The LLM_* variables win because tools often export ANTHROPIC_/OPENAI_ variables shell-wide."""
    gateway = (env.get('LLM_GATEWAY_URL') or '').rstrip('/')
    return (env.get('LLM_BASE_URL') or (f'{gateway}/{provider}/v1' if gateway else '') or env.get(own_var) or default).rstrip('/')


def create_generator(env: Mapping[str, str] | None = None) -> Generator | None:
    env = os.environ if env is None else env
    provider = (env.get('LLM_PROVIDER') or '').lower()
    if not provider:
        return None
    model = env.get('LLM_MODEL')
    if not model:
        raise ValueError('LLM_PROVIDER is set but LLM_MODEL is missing (set it to a current model ID from your provider).')
    if provider == 'openai':
        base = _base_url(env, 'openai', 'OPENAI_BASE_URL', 'https://api.openai.com/v1')
        gateway = 'api.openai.com' not in base
        key = (env.get('AI_GATEWAY_API_KEY') or env.get('OPENAI_API_KEY')) if gateway else env.get('OPENAI_API_KEY')
        if not key:
            raise ValueError('LLM_PROVIDER=openai requires OPENAI_API_KEY (or AI_GATEWAY_API_KEY with a gateway URL)')
        api = (env.get('LLM_API') or 'responses').lower()
        if api not in ('responses', 'chat'):
            raise ValueError('LLM_API must be "responses" or "chat"')
        headers = {'authorization': f'Bearer {key}'}
        # Reasoning models: lower effort answers much faster; grounded answers from a few excerpts rarely need more.
        effort = env.get('LLM_REASONING_EFFORT')

        async def openai(p: dict) -> str:
            if api == 'responses':
                r = await _post_json(f'{base}/responses', headers,
                                     {'model': model, 'instructions': p['system'], 'input': p['user'], 'temperature': 0,
                                      **({'reasoning': {'effort': effort}} if effort else {})}, 'OpenAI')
                return '\n'.join(c['text'] for o in r.get('output') or [] if o.get('type') == 'message'
                                 for c in o.get('content') or [] if c.get('type') == 'output_text')
            r = await _post_json(f'{base}/chat/completions', headers,
                                 {'model': model, 'temperature': 0,
                                  'messages': [{'role': 'system', 'content': p['system']}, {'role': 'user', 'content': p['user']}]}, 'OpenAI')
            return r['choices'][0]['message']['content']
        return Generator(f"OpenAI {model}{' via gateway' if gateway else ''}", openai)
    if provider == 'anthropic':
        base = _base_url(env, 'anthropic', 'ANTHROPIC_BASE_URL', 'https://api.anthropic.com/v1')
        gateway = 'api.anthropic.com' not in base
        # Through a gateway, prefer the gateway key: a shell-wide ANTHROPIC_API_KEY is usually a direct Anthropic key.
        key = (env.get('AI_GATEWAY_API_KEY') or env.get('ANTHROPIC_API_KEY')) if gateway else env.get('ANTHROPIC_API_KEY')
        if not key:
            raise ValueError('LLM_PROVIDER=anthropic requires ANTHROPIC_API_KEY (or AI_GATEWAY_API_KEY with a gateway URL)')
        headers = {'x-api-key': key, 'anthropic-version': '2023-06-01'}

        async def anthropic(p: dict) -> str:
            r = await _post_json(f'{base}/messages', headers,
                                 {'model': model, 'max_tokens': 700, 'temperature': 0, 'system': p['system'],
                                  'messages': [{'role': 'user', 'content': p['user']}]}, 'Anthropic')
            return '\n'.join(c['text'] for c in r['content'] if c.get('type') == 'text')
        return Generator(f"Anthropic {model}{' via gateway' if gateway else ''}", anthropic)
    raise ValueError(f'Unsupported LLM_PROVIDER "{provider}" (use openai or anthropic)')


def context_for(profile: dict, item: dict) -> str:
    """Public, citation-friendly context block for one product. Account fields are deliberately excluded."""
    cat = next((c for c in profile['categories'] if c['id'] == item.get('category')), None)
    labels = {a['key']: a['label'] for a in (cat or {}).get('attributes', [])}
    ext = (profile.get('sourceOfRecord') or {}).get('externalId')
    lines = [
        f"[{item['sku']}] {item.get('name')}",
        f"Category: {(cat or {}).get('label') or item.get('category')}",
        f"{ext['label']}: {item[ext['field']]}" if ext and item.get(ext['field']) else None,
        f"Type: {item['brandGenericDesignation']}" if item.get('brandGenericDesignation') else None,
        f"Generic name: {item['activeIngredient']}" if item.get('activeIngredient') else None,
        f"Therapeutic class: {item['therapeuticClass']}" if item.get('therapeuticClass') else None,
        f"Orange Book code: {item['obc']}" if item.get('obc') else None,
        f"Hazmat: {item['hazmat']}" if item.get('hazmat') else None,
        f"Storage: {item['storageCondition']}" if item.get('storageCondition') else None,
        f"Manufacturer: {js_str(item.get('manufacturer'))}",
        *(f'{labels.get(k, k)}: {js_str(v)}' for k, v in (item.get('attributes') or {}).items()),
        f"Handling: {', '.join(item['handlingFlags'])}" if item.get('handlingFlags') else None,
        f"Description: {js_str(item.get('description'))}",
    ]
    return '\n'.join(x for x in lines if x)


def build_prompt(profile: dict, question: str, items: list[dict]) -> dict:
    rag = profile.get('rag') or {}
    system = '\n'.join([
        f"You are the {rag.get('assistantName') or 'catalog assistant'} for {profile['retailer']['name']}.",
        'Answer using ONLY the catalog excerpts provided. If they do not contain the answer, say so plainly.',
        'Cite every product you mention with its SKU in square brackets, exactly as given, e.g. [ABC-123456]. Do not cite anything else.',
        'Do not infer attributes that are not in the excerpts. Semantic similarity does not mean products are equivalent or interchangeable.',
        *(rag.get('instructions') or []),
        'Be concise: a short summary sentence, then a bulleted list of the relevant products.',
    ])
    excerpts = '\n\n---\n\n'.join(context_for(profile, i) for i in items)
    return {'system': system, 'user': f'Catalog excerpts:\n\n{excerpts}\n\nQuestion: {question}'}


def _template_answer(question: str, items: list[dict]) -> str:
    """Deterministic fallback used when no LLM is configured. Clearly labeled SIMULATED."""
    if not items:
        return 'No catalog content matched this question.'
    lines = []
    for i in items:
        a = i.get('attributes') or {}
        detail = '; '.join(js_str(x) for x in [a.get('packageDescription') or a.get('packSize'), a.get('presentation'),
                                               a.get('storageTemperature'), *(i.get('handlingFlags') or [])] if x)
        lines.append(f"- {i.get('name')} — {i.get('manufacturer')}{f' ({detail})' if detail else ''} [{i['sku']}]")
    return ('These catalog items are the closest matches for your question, based on their catalog descriptions and attributes:\n'
            + '\n'.join(lines) + '\n\nVerify the SKU and attributes on each product page.')


_CITE = re.compile(r'\[([A-Z0-9]{2,6}-\d{5,6})\]')


def extract_citations(text) -> list[str]:
    return uniq(_CITE.findall(js_str(text)))


class Rag:
    def __init__(self, profile: dict, svc, generator: Generator | None = None):
        self.profile, self.svc, self.generator = profile, svc, generator
        self.top_k = (profile.get('rag') or {}).get('topK') or 6
        self.label = f'RAG · {generator.label}' if generator else 'RAG · SIMULATED generation (template answer, no LLM configured)'
        self.simulated = generator is None

    async def ask(self, q: str = '', category: str | None = None, filters: dict | None = None, persona: str | dict | None = None,
                  intents: list[dict] | None = None, query_vector: list[float] | None = None, rerank: bool | None = None) -> dict:
        filters = filters or {}
        profile, svc = self.profile, self.svc
        question = (q or '').strip()
        if not (profile.get('rag') or {}).get('enabled'):
            return {'kind': 'rag', 'disabled': True, 'items': [], 'note': 'RAG is not enabled for this profile.'}
        if not question:
            return {'kind': 'rag', 'items': [], 'note': 'Ask a question about product characteristics.'}
        t0 = time.monotonic()
        # Guardrails + identifier short-circuit, without running retrieval.
        lower = question.lower()
        policy = profile.get('contentPolicy') or {}
        if any(t in lower for t in policy.get('semanticBlockedTerms') or []):
            return {'kind': 'rag', 'blocked': True, 'items': [], 'total': 0, 'note': policy['blockedMessage']}
        if svc.is_identifier(question):
            return {**(await svc.search(q=question, persona=persona)), 'kind': 'identifier'}
        h = await svc.hybrid(q=question, category=category, filters=filters, persona=persona, limit=self.top_k,
                             intents=intents or [], query_vector=query_vector, rerank=rerank)
        items = h['items']
        prompt = build_prompt(profile, question, items)
        t1 = time.monotonic()
        answer = await self.generator.generate(prompt) if self.generator else _template_answer(question, items)
        cited = extract_citations(answer)
        retrieved = {i['sku'] for i in items}
        return {
            'kind': 'rag', 'query': question, 'answer': answer,
            'citations': [s for s in cited if s in retrieved],
            'unsupportedCitations': [s for s in cited if s not in retrieved],
            'total': len(items), 'items': items,
            'filtersApplied': {'category': category or None, **filters},
            'access': h['access'],
            'generation': {'provider': self.generator.label if self.generator else 'SIMULATED template (no LLM)', 'simulated': self.simulated},
            'timings': {'retrievalMs': round((t1 - t0) * 1000), 'generationMs': round((time.monotonic() - t1) * 1000)},
            'note': 'Answer generated only from the public catalog excerpts listed below. It is not clinical advice and does not establish '
                    'product equivalence; prices and stock are never sent to the model.',
            'debug': {'retrieval': {**h['debug'], 'plan': h['plan']}, 'prompt': prompt},
        }


def create_rag(profile: dict, svc, generator: Generator | None = None) -> Rag:
    return Rag(profile, svc, generator)
