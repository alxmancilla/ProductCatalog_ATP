"""
Deterministically generate synthetic catalog products and account-specific offers from a profile.
Same profile + count + seed => same SKUs, prices and lists (deterministic PRNG).
"""
from __future__ import annotations

import copy
import itertools
import math
import re
from datetime import datetime, timedelta, timezone

from .atp import fulfillment, generate_inventory
from .jsutil import M32, get_path, imul, js_round, js_str, set_path, uniq
from .profile import load_synthetic
from .schema import SCHEMA_VERSION, validate_product


def rng(seed: int):
    """mulberry32 — identical output to the JS implementation."""
    a = seed & M32

    def nxt() -> float:
        nonlocal a
        a = (a + 0x6D2B79F5) & M32
        t = a
        t = imul(t ^ (t >> 15), t | 1)
        t ^= (t + imul(t ^ (t >> 7), t | 61)) & M32
        return ((t ^ (t >> 14)) & M32) / 4294967296
    return nxt


def _resolve_pool(syn: dict, ref):
    if ref is None:
        return None
    if isinstance(ref, str):
        return _resolve_pool(syn, syn['pools'].get(ref))
    if isinstance(ref, list):
        return ref
    if ref.get('fromList'):
        out = []
        for v in syn['lists'][ref['fromList']]:
            o: dict = {}
            set_path(o, ref['field'], v)
            out.append(o)
        return out
    if ref.get('field'):
        out = []
        for v in ref['values']:
            o = {}
            set_path(o, ref['field'], v)
            if v in (ref.get('priceFactors') or {}):  # e.g. a 4-person tent costs more than a 1-person one
                o['_priceFactor'] = ref['priceFactors'][v]
            out.append(o)
        return out
    raise ValueError(f'Unsupported pool definition: {ref!r}')


def _merge(target: dict, patch: dict) -> dict:
    for k, v in patch.items():
        if k == 'pools':
            continue
        if k == '_priceFactor':
            target['_price'] = (target['_price'] if target.get('_price') is not None else 1) * v
        elif k == 'handlingFlags':
            target['handlingFlags'] = uniq([*(target.get('handlingFlags') or []), *v])
        elif isinstance(v, dict):
            target[k] = _merge(dict(target.get(k) or {}), v)
        else:
            target[k] = copy.deepcopy(v) if isinstance(v, list) else v
    return target


_TPL = re.compile(r'\{([\w.]+)\}')


def _fill(tpl: str, rec: dict) -> str:
    def rep(m):
        v = get_path(rec, m.group(1))
        return '' if v is None else js_str(v)
    return re.sub(r'\s+', ' ', _TPL.sub(rep, tpl)).strip()


def _combos_for(syn: dict, cat_cfg: dict) -> list[dict]:
    out = []
    for fam_idx, family in enumerate(cat_cfg['families']):
        pools = []
        for name in cat_cfg.get('poolOrder') or []:
            ref = (family.get('pools') or {}).get(name)
            if ref is None:
                ref = (cat_cfg.get('pools') or {}).get(name)
            pool = _resolve_pool(syn, ref)
            if pool is not None:
                pools.append(pool)
        for picks in itertools.product(*[list(enumerate(p)) for p in pools]):
            out.append({'family': family, 'famIdx': fam_idx, 'picks': [{'p': p, 'idx': idx} for idx, p in picks]})
    return out


def _allocate(profile: dict, capacities: dict, count: int) -> dict:
    """Allocate `count` items across categories by profile weight, respecting each category's capacity."""
    alloc = {c['id']: 0 for c in profile['categories']}
    remaining = min(count, sum(capacities.values()))
    while remaining > 0:
        open_ = [c for c in profile['categories'] if alloc[c['id']] < capacities[c['id']]]
        total_w = sum(c.get('weight') or 1 for c in open_)
        given = 0
        for c in open_:
            share = max(1, math.floor((remaining * (c.get('weight') or 1)) / total_w))
            take = min(share, capacities[c['id']] - alloc[c['id']], remaining - given)
            alloc[c['id']] += take
            given += take
            if given >= remaining:
                break
        remaining -= given
        if not given:
            break
    return alloc


def external_id_for(profile: dict, n: int) -> str:
    ext = profile['sourceOfRecord']['externalId']
    return str(ext['start'] + n).rjust(ext['padTo'], '0')


def ndc_for(profile: dict, n: int, manufacturer: str | None) -> str:
    """A fictional National Drug Code in 5-4-2 form. The labeler segment follows the manufacturer (as in real NDCs);
    product + package come from the SKU number, so every SKU's NDC is unique. The labeler prefix marks them synthetic."""
    cfg = profile['catalog']['ndc']
    lab = cfg.get('labelerPrefix', '99') + str(sum(map(ord, manufacturer or '')) % 1000).rjust(5 - len(cfg.get('labelerPrefix', '99')), '0')
    return f'{lab}-{n // 10:04d}-{n % 10:02d}'


def _sources_for(profile: dict, n: int, synced_at: datetime) -> dict:
    """Provenance stamp: the profile's system of record (e.g. SAP) or a generic ERP/PIM pair."""
    sor = profile.get('sourceOfRecord')
    if not sor:
        return {
            'erp': {'system': 'ERP item master (simulated)', 'itemId': f'ERP-{100000 + n}', 'syncedAt': synced_at},
            'pim': {'system': 'Catalog/PIM (simulated)', 'contentVersion': 1 + (n % 4), 'syncedAt': synced_at},
        }
    return {
        sor['key']: {
            'system': sor['label'], 'materialNumber': external_id_for(profile, n), 'materialType': sor.get('materialType'),
            'plant': sor.get('plant'), 'salesOrg': sor.get('salesOrg'), 'syncedAt': synced_at,
        },
    }


def _ms(ms: int) -> timedelta:
    return timedelta(milliseconds=ms)


def generate_catalog(profile: dict, count: int | None = None, seed: int = 42) -> dict:
    count = profile['catalog']['defaultSeedCount'] if count is None else count
    syn = load_synthetic(profile)
    random = rng(seed)
    per_cat = {}
    for c in profile['categories']:
        cfg = syn['categories'].get(c['id'])
        if not cfg:
            raise ValueError(f"synthetic.json has no generator for category {c['id']}")
        per_cat[c['id']] = _combos_for(syn, cfg)
    capacities = {k: len(v) for k, v in per_cat.items()}
    capacity = sum(capacities.values())
    if count > capacity:
        raise ValueError(f'Requested {count} products but the synthetic templates can produce at most {capacity}. '
                         'Add families or pool values in synthetic.json.')
    alloc = _allocate(profile, capacities, count)

    synced_at = datetime(2026, 11, 1, 6, 0, 0, tzinfo=timezone.utc)
    products: list[dict] = []
    internal: dict[str, dict] = {}
    cat_cfg = profile['catalog']
    ext = (profile.get('sourceOfRecord') or {}).get('externalId')
    n = 0
    for cat_idx, c in enumerate(profile['categories']):
        combos = per_cat[c['id']]
        cr = rng(seed + cat_idx * 7919)
        # Fisher-Yates with a per-category seed, then take the first N; always keep one combo per family first.
        order = list(range(len(combos)))
        for i in range(len(order) - 1, 0, -1):
            j = math.floor(cr() * (i + 1))
            order[i], order[j] = order[j], order[i]
        first_per_family: dict[int, int] = {}
        for i in order:
            first_per_family.setdefault(combos[i]['famIdx'], i)
        firsts = list(first_per_family.values())
        first_set = set(firsts)
        picked = [*firsts, *(i for i in order if i not in first_set)][:alloc[c['id']]]
        cfg = syn['categories'][c['id']]
        for i in picked:
            family, fam_idx, picks = combos[i]['family'], combos[i]['famIdx'], combos[i]['picks']
            rec = _merge(_merge({}, cfg.get('defaults') or {}), family)
            for pk in picks:
                _merge(rec, pk['p'])
            n += 1
            sku = f"{cat_cfg['skuPrefix']}-{str(100000 + n).rjust(6, '0')}"
            first_idx = picks[0]['idx'] if picks else 0
            product_id = f"{cat_cfg['productIdPrefix']}-{str(cat_idx + 1).rjust(2, '0')}{str(fam_idx + 1).rjust(2, '0')}{first_idx}"
            doc = {
                '_id': sku, 'schemaVersion': SCHEMA_VERSION, 'productId': product_id, 'sku': sku, 'retailerId': profile['id'],
                'category': c['id'],
                'name': _fill(cfg['nameTemplate'], rec),
                'title': _fill(cfg.get('titleTemplate') or cfg['nameTemplate'], rec),
            }
            for k in ('brand', 'brandGenericDesignation'):
                if rec.get(k) is not None:
                    doc[k] = rec[k]
            if rec.get('activeIngredient'):
                doc['activeIngredient'] = rec['activeIngredient']
            if rec.get('manufacturer') is not None:
                doc['manufacturer'] = rec['manufacturer']
            for a in profile['commonAttributes']:  # any other profile-defined top-level attribute (e.g. therapeuticClass)
                if a['path'] not in doc and a['path'] not in ('description', 'handlingFlags') and rec.get(a['path']) is not None:
                    doc[a['path']] = rec[a['path']]
            doc.update({
                'description': _fill(cfg['descriptionTemplate'], rec),
                'attributes': rec.get('attributes') or {},
                'handlingFlags': rec.get('handlingFlags') or [],
                'status': 'active',
                'sources': _sources_for(profile, n, synced_at),
                'updatedAt': synced_at,
            })
            if ext:
                doc[ext['field']] = external_id_for(profile, n)
            if (profile['catalog'].get('ndc') or {}).get('field'):
                doc[profile['catalog']['ndc']['field']] = ndc_for(profile, n, doc.get('manufacturer'))
            base_price = (family.get('_basePrice') or 10) * (rec.get('_price') or 1)
            list_cfg = (profile.get('pricing') or {}).get('listPrice')
            if list_cfg:  # a public list price; account prices (offers) are derived from the same base, below it
                doc[list_cfg.get('field', 'listPrice')] = js_round(base_price * float(list_cfg.get('markup', 1.12)) * 100) / 100
            problems = validate_product(profile, doc)
            if problems:
                raise ValueError(f"Generated invalid product {sku}: {'; '.join(problems)}")
            products.append(doc)
            internal[sku] = {'basePrice': base_price}

    offers: list[dict] = []
    account_data = profile.get('accountData') or {}
    synth_acct = account_data.get('synthetic')
    accounts = [p['accountId'] for p in profile['personas'] if (profile['roles'].get(p['role']) or {}).get('accountFields')]
    if synth_acct:
        statuses = synth_acct['statuses']
        total_w = sum(x['weight'] for x in statuses)
        for account_id in accounts:
            factor = (synth_acct.get('accountPriceFactors') or {}).get(account_id, 1)
            for prod in products:
                r, status = random() * total_w, statuses[0]
                for s in statuses:
                    r -= s['weight']
                    if r < 0:
                        status = s
                        break
                price = js_round(internal[prod['sku']]['basePrice'] * factor * (0.95 + random() * 0.1) * 100) / 100
                band = status['bands'][math.floor(random() * len(status['bands']))]
                effective_at = synced_at + _ms(math.floor(random() * 86400000 * 10))
                offers.append({
                    '_id': f"{account_id}:{prod['sku']}", 'schemaVersion': SCHEMA_VERSION, 'accountId': account_id,
                    'sku': prod['sku'], 'productId': prod['productId'],
                    'price': price,
                    'currency': cat_cfg['currency'],
                    'inventoryStatus': status['value'],
                    'quantityBand': band,
                    'effectiveAt': effective_at,
                    'source': account_data.get('sourceSystem'),
                })

    # Synthetic account reorder lists (account-specific, restricted like offers).
    account_lists: list[dict] = []
    reorder_cfg = account_data.get('reorder')
    if reorder_cfg:
        for account_id in accounts:
            ar = rng(seed + len(account_id) * 131 + ord(account_id[-1]))
            picked_skus: dict[str, None] = {}
            while len(picked_skus) < min(reorder_cfg['itemsPerAccount'], len(products)):
                picked_skus[products[math.floor(ar() * len(products))]['sku']] = None
            items = []
            for i, sku in enumerate(picked_skus):
                last_qty = 1 + math.floor(ar() * 12)
                times = 2 + math.floor(ar() * 20)
                items.append({'sku': sku, 'lastOrderedAt': synced_at - _ms((i + 1) * 3 * 86400000),
                              'lastQuantity': last_qty, 'timesOrdered': times})
            account_lists.append({
                '_id': f'{account_id}:reorder', 'schemaVersion': SCHEMA_VERSION, 'accountId': account_id, 'type': 'reorder',
                'items': items, 'source': 'Order history (simulated)',
            })
    inventory = generate_inventory(profile, products) if fulfillment(profile) else []
    return {'products': products, 'offers': offers, 'accountLists': account_lists, 'inventory': inventory,
            'stats': {'requested': count, 'generated': len(products), 'capacity': capacity, 'perCategory': alloc}}
