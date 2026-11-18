/** Does a returned product satisfy a profile `expect` clause? Used by tests and scripts/eval-semantic.js. */
export function matchesExpectation(item, expect = {}) {
  if (expect.category && item.category !== expect.category) return false;
  if (expect.anyFlag && !expect.anyFlag.some((f) => item.handlingFlags?.includes(f))) return false;
  if (expect.attribute) {
    const [k, v] = expect.attribute;
    if (item.attributes?.[k] !== v) return false;
  }
  return true;
}
