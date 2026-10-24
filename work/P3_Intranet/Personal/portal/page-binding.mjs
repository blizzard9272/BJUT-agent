export function selectUniqueBoundPage(observations) {
  const rows = Array.isArray(observations) ? observations : [];
  const structurallyReady = rows.map((row, index) => ({ row, index }))
    .filter(({ row }) => row?.identityConfirmed === true && row?.structureConfirmed === true);
  if (structurallyReady.length === 1) return { index: structurallyReady[0].index, reason: null };
  if (structurallyReady.length > 1) return { index: null, reason: 'entry_locator_stale_or_ambiguous' };

  const authenticated = rows.map((row, index) => ({ row, index }))
    .filter(({ row }) => row?.identityConfirmed === true && row?.pageBound === true);
  if (authenticated.length === 1) return { index: authenticated[0].index, reason: null };
  if (authenticated.length > 1) return { index: null, reason: 'entry_locator_stale_or_ambiguous' };
  return { index: null, reason: 'page_frame_binding_lost' };
}
