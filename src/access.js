/**
 * Server-side visibility rules driven by the retailer profile.
 * The browser never receives restricted values unless the (demo) persona's role allows it.
 * In production this decision must come from a verified identity/entitlement service, not a header.
 */
export function resolvePersona(profile, personaId) {
  return profile.personas.find((p) => p.id === personaId) || profile.personas.find((p) => !profile.roles[p.role]?.accountFields);
}

export const canSeeAccountFields = (profile, persona) => !!profile.roles[persona.role]?.accountFields;

/** MongoDB projection for public product content (also used in Atlas pipelines). */
export function publicProjection(profile) {
  return Object.fromEntries(profile.visibility.publicProductFields.map((f) => [f, 1]));
}

export function pickPublic(profile, doc) {
  const out = {};
  for (const f of profile.visibility.publicProductFields) if (doc[f] !== undefined) out[f] = doc[f];
  return out;
}

/**
 * Shape one product for a persona: public fields + only the configured restricted fields when allowed.
 * `restricted` describes what exists (labels only), so the UI can explain gating without seeing values.
 */
export function shapeProduct(profile, doc, persona, offer) {
  const allowed = canSeeAccountFields(profile, persona);
  const product = pickPublic(profile, doc);
  const restricted = profile.visibility.restrictedFields.map((f) => ({
    key: f.key, label: f.label, format: f.format, explanation: f.explanation, visible: allowed && !!offer,
  }));
  if (allowed && offer) {
    product.account = { accountId: persona.accountId, currency: offer.currency };
    for (const f of profile.visibility.restrictedFields) if (offer[f.key] !== undefined) product.account[f.key] = offer[f.key];
  }
  return { ...product, restricted };
}

export function accessSummary(profile, persona) {
  const allowed = canSeeAccountFields(profile, persona);
  return {
    persona: { id: persona.id, label: persona.label, role: persona.role, roleLabel: profile.roles[persona.role].label },
    restrictedFieldsVisible: allowed,
    note: allowed
      ? `Showing configured account fields for demo account ${persona.accountId}. Demo persona switch — not real authentication.`
      : `Restricted fields (${profile.visibility.restrictedFields.map((f) => f.label).join(', ')}) are not returned for this persona.`,
  };
}
