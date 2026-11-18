def matches_expectation(item: dict | None, expect: dict | None = None) -> bool:
    """Does a returned product satisfy a profile `expect` clause? Used by tests and scripts/eval_semantic.py."""
    expect = expect or {}
    if item is None:
        return False
    if expect.get('category') and item.get('category') != expect['category']:
        return False
    if expect.get('anyFlag') and not any(f in (item.get('handlingFlags') or []) for f in expect['anyFlag']):
        return False
    if expect.get('attribute'):
        k, v = expect['attribute']
        if (item.get('attributes') or {}).get(k) != v:
            return False
    return True
