"""
Schema rules generated from the retailer profile.
Core fields are strictly typed; category-specific attributes are validated per category
(required keys only), so new attributes can be added without a migration.
"""
from __future__ import annotations

import re

# Bump when the product document shape changes; readers/migrations branch on it (schema-versioning pattern).
SCHEMA_VERSION = 1
CORE_REQUIRED = ['_id', 'schemaVersion', 'productId', 'sku', 'retailerId', 'category', 'name', 'title', 'description',
                 'attributes', 'status', 'updatedAt']


def _ext(profile: dict) -> dict | None:
    return (profile.get('sourceOfRecord') or {}).get('externalId')


def build_json_schema(profile: dict) -> dict:
    ext = _ext(profile)
    return {
        '$jsonSchema': {
            'bsonType': 'object',
            'required': CORE_REQUIRED,
            'properties': {
                '_id': {'bsonType': 'string'},
                'schemaVersion': {'bsonType': 'int', 'minimum': 1},
                'productId': {'bsonType': 'string'},
                'sku': {'bsonType': 'string', 'pattern': profile['catalog']['skuPattern']},
                'retailerId': {'enum': [profile['id']]},
                'category': {'enum': [c['id'] for c in profile['categories']]},
                'name': {'bsonType': 'string', 'minLength': 3},
                'description': {'bsonType': 'string'},
                'brand': {'bsonType': 'string'},
                'manufacturer': {'bsonType': 'string'},
                'handlingFlags': {'bsonType': 'array', 'items': {'bsonType': 'string'}},
                'attributes': {'bsonType': 'object'},
                'status': {'enum': ['active', 'discontinued', 'draft']},
                'updatedAt': {'bsonType': 'date'},
                'embedding': {'bsonType': ['array', 'binData']},  # binData = BSON float32 vector (default storage)
                'embeddingText': {'bsonType': 'string'},  # public text that is embedded (by the app or by Atlas autoEmbed)
                **({ext['field']: {'bsonType': 'string', 'pattern': f"^\\d{{{ext['padTo']}}}$"}} if ext else {}),
                **({ndc: {'bsonType': 'string', 'pattern': '^\\d{5}-\\d{4}-\\d{2}$'}} if (ndc := (profile['catalog'].get('ndc') or {}).get('field')) else {}),
                **({lp: {'bsonType': ['double', 'int', 'long', 'decimal'], 'minimum': 0}}
                   if (lp := ((profile.get('pricing') or {}).get('listPrice') or {}).get('field')) else {}),
            },
            'oneOf': [{
                'properties': {
                    'category': {'enum': [c['id']]},
                    'attributes': {'bsonType': 'object', 'required': [a['key'] for a in c['attributes'] if a.get('required')]},
                },
            } for c in profile['categories']],
        },
    }


def _missing(v) -> bool:
    return v is None or v == ''


def validate_product(profile: dict, doc: dict) -> list[str]:
    """Same rules, evaluated in-process (used by seeding and mock mode). Returns a list of problems."""
    problems = [f'missing {k}' for k in CORE_REQUIRED if _missing(doc.get(k))]
    pattern = profile['catalog']['skuPattern']
    if doc.get('sku') and not re.search(pattern, doc['sku']):
        problems.append(f"sku {doc['sku']} does not match {pattern}")
    cat = next((c for c in profile['categories'] if c['id'] == doc.get('category')), None)
    if not cat:
        problems.append(f"unknown category {doc.get('category')}")
    else:
        attrs = doc.get('attributes') or {}
        for a in cat['attributes']:
            if a.get('required') and a['key'] not in attrs:
                problems.append(f"category {cat['id']} requires attributes.{a['key']}")
    ext = _ext(profile)
    if ext and ext['field'] in doc and not re.search(f"^\\d{{{ext['padTo']}}}$", str(doc[ext['field']])):
        problems.append(f"{ext['field']} must be {ext['padTo']} digits")
    if 'handlingFlags' in doc and doc['handlingFlags'] is not None and not isinstance(doc['handlingFlags'], list):
        problems.append('handlingFlags must be an array')
    for f in profile['visibility'].get('restrictedFields') or []:
        if f['key'] in doc:
            problems.append(f"restricted field \"{f['key']}\" must not be stored on the public product document")
    return problems


def build_offers_json_schema(profile: dict) -> dict:
    """Validator for account-specific offers (restricted price/availability projection)."""
    statuses = [x['value'] for x in (((profile.get('accountData') or {}).get('synthetic') or {}).get('statuses') or [])]
    return {
        '$jsonSchema': {
            'bsonType': 'object',
            'required': ['_id', 'schemaVersion', 'accountId', 'sku', 'price', 'currency', 'inventoryStatus', 'effectiveAt'],
            'properties': {
                '_id': {'bsonType': 'string'},
                'schemaVersion': {'bsonType': 'int', 'minimum': 1},
                'accountId': {'bsonType': 'string', 'minLength': 1},
                'sku': {'bsonType': 'string', 'pattern': profile['catalog']['skuPattern']},
                'productId': {'bsonType': 'string'},
                'price': {'bsonType': ['double', 'int', 'long', 'decimal'], 'minimum': 0},
                'currency': {'bsonType': 'string', 'pattern': '^[A-Z]{3}$'},
                'inventoryStatus': {'enum': statuses} if statuses else {'bsonType': 'string'},
                'quantityBand': {'bsonType': 'string'},
                'effectiveAt': {'bsonType': 'date'},
                'source': {'bsonType': 'string'},
            },
        },
    }


def build_account_lists_json_schema(profile: dict) -> dict:
    """
    Validator for account lists (e.g. reorder list). The embedded items array is BOUNDED (maxItems):
    full order history belongs in its own collection; this document holds a computed top-N list.
    """
    mx = max(50, (((profile.get('accountData') or {}).get('reorder') or {}).get('itemsPerAccount') or 0))
    return {
        '$jsonSchema': {
            'bsonType': 'object',
            'required': ['_id', 'schemaVersion', 'accountId', 'type', 'items'],
            'properties': {
                '_id': {'bsonType': 'string'},
                'schemaVersion': {'bsonType': 'int', 'minimum': 1},
                'accountId': {'bsonType': 'string', 'minLength': 1},
                'type': {'enum': ['reorder', 'favorites']},
                'source': {'bsonType': 'string'},
                'items': {
                    'bsonType': 'array', 'maxItems': mx,
                    'items': {
                        'bsonType': 'object', 'required': ['sku'],
                        'properties': {
                            'sku': {'bsonType': 'string', 'pattern': profile['catalog']['skuPattern']},
                            'lastOrderedAt': {'bsonType': 'date'},
                            'lastQuantity': {'bsonType': 'int', 'minimum': 0},
                            'timesOrdered': {'bsonType': 'int', 'minimum': 0},
                        },
                    },
                },
            },
        },
    }


def build_inventory_json_schema(profile: dict) -> dict:
    """Validator for per-location inventory (ATP). Quantities can never go negative, even if application code is wrong."""
    count = {'bsonType': ['int', 'long'], 'minimum': 0}
    locs = [x['id'] for x in (profile.get('fulfillment') or {}).get('locations') or []]
    return {
        '$jsonSchema': {
            'bsonType': 'object',
            'required': ['_id', 'sku', 'productId', 'locationId', 'onHand', 'reserved', 'safetyStock', 'onlineEnabled', 'atp'],
            'properties': {
                '_id': {'bsonType': 'string'},
                'schemaVersion': {'bsonType': 'int', 'minimum': 1},
                'sku': {'bsonType': 'string', 'pattern': profile['catalog']['skuPattern']},
                'productId': {'bsonType': 'string'},
                'locationId': {'enum': locs} if locs else {'bsonType': 'string'},
                'onHand': count, 'reserved': count, 'safetyStock': count, 'atp': count,
                'onlineEnabled': {'bsonType': 'bool'},
                'updatedAt': {'bsonType': 'date'},
            },
        },
    }


def build_capacity_json_schema(profile: dict) -> dict:
    """Validator for per-store daily pickup capacity: `used` can never exceed `limit`, and every day expires (TTL)."""
    locs = [x['id'] for x in (profile.get('fulfillment') or {}).get('locations') or [] if x.get('pickupCapacity')]
    return {
        '$jsonSchema': {
            'bsonType': 'object',
            'required': ['_id', 'locationId', 'date', 'limit', 'used', 'expiresAt'],
            'properties': {
                '_id': {'bsonType': 'string', 'pattern': r'^[A-Z0-9]+:\d{4}-\d{2}-\d{2}$'},
                'schemaVersion': {'bsonType': 'int', 'minimum': 1},
                'locationId': {'enum': locs} if locs else {'bsonType': 'string'},
                'date': {'bsonType': 'string', 'pattern': r'^\d{4}-\d{2}-\d{2}$'},  # store-local business day
                'limit': {'bsonType': ['int', 'long'], 'minimum': 1},
                'used': {'bsonType': ['int', 'long'], 'minimum': 0},
                'expiresAt': {'bsonType': 'date'},
            },
        },
        '$expr': {'$lte': ['$used', '$limit']},
    }


def build_reservations_json_schema(profile: dict) -> dict:
    """Validator for holds: positive quantity, known location, and a real expiry date for the TTL index."""
    locs = [x['id'] for x in (profile.get('fulfillment') or {}).get('locations') or []]
    return {
        '$jsonSchema': {
            'bsonType': 'object',
            'required': ['_id', 'sku', 'locationId', 'qty', 'createdAt', 'expiresAt'],
            'properties': {
                '_id': {'bsonType': 'string'},
                'schemaVersion': {'bsonType': 'int', 'minimum': 1},
                'sku': {'bsonType': 'string', 'pattern': profile['catalog']['skuPattern']},
                'locationId': {'enum': locs} if locs else {'bsonType': 'string'},
                'qty': {'bsonType': ['int', 'long'], 'minimum': 1},
                'slotId': {'bsonType': ['string', 'null']},
                'createdAt': {'bsonType': 'date'},
                'expiresAt': {'bsonType': 'date'},
                'released': {'bsonType': 'string'},
                'cartId': {'bsonType': 'string'},
                'lineId': {'bsonType': 'string'},
            },
        },
    }


def build_cart_json_schema(profile: dict) -> dict:
    """Validator for carts: one per account, a BOUNDED list of lines (maxItems), positive quantities, and an
    `expiresAt` date for the TTL index that removes abandoned carts."""
    locs = [x['id'] for x in (profile.get('fulfillment') or {}).get('locations') or []]
    mx = int((profile.get('ordering') or {}).get('maxLines') or 20)
    return {
        '$jsonSchema': {
            'bsonType': 'object',
            'required': ['_id', 'accountId', 'items', 'updatedAt', 'expiresAt'],
            'properties': {
                '_id': {'bsonType': 'string', 'pattern': '^cart:'},
                'schemaVersion': {'bsonType': 'int', 'minimum': 1},
                'accountId': {'bsonType': 'string'},
                'items': {
                    'bsonType': 'array', 'maxItems': mx,
                    'items': {
                        'bsonType': 'object',
                        'required': ['lineId', 'sku', 'qty', 'mode', 'locationId', 'holdId'],
                        'properties': {
                            'sku': {'bsonType': 'string', 'pattern': profile['catalog']['skuPattern']},
                            'qty': {'bsonType': ['int', 'long'], 'minimum': 1},
                            'mode': {'enum': ['pickup', 'ship']},
                            'locationId': {'enum': locs} if locs else {'bsonType': 'string'},
                            'holdId': {'bsonType': 'string'},
                        },
                    },
                },
                'updatedAt': {'bsonType': 'date'},
                'expiresAt': {'bsonType': 'date'},
            },
        },
    }


def build_orders_json_schema(profile: dict) -> dict:
    """Validator for orders: at least one line, positive quantities, non-negative prices."""
    money = {'bsonType': ['double', 'int', 'long', 'decimal', 'null'], 'minimum': 0}
    return {
        '$jsonSchema': {
            'bsonType': 'object',
            'required': ['_id', 'accountId', 'status', 'lines', 'totals', 'placedAt'],
            'properties': {
                '_id': {'bsonType': 'string'},
                'schemaVersion': {'bsonType': 'int', 'minimum': 1},
                'accountId': {'bsonType': 'string'},
                'status': {'enum': ['confirmed', 'cancelled']},
                'lines': {
                    'bsonType': 'array', 'minItems': 1,
                    'items': {
                        'bsonType': 'object',
                        'required': ['sku', 'qty', 'locationId'],
                        'properties': {
                            'sku': {'bsonType': 'string', 'pattern': profile['catalog']['skuPattern']},
                            'qty': {'bsonType': ['int', 'long'], 'minimum': 1},
                            'unitPrice': money, 'lineTotal': money,
                        },
                    },
                },
                'placedAt': {'bsonType': 'date'},
            },
        },
    }
