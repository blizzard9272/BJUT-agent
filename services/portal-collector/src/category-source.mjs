// Shared readiness and unique page/frame resolution for production and probes.
export async function waitForUniqueCategorySource({ page, category, resolve,
  isBound, recognizedList, attempts = 20 }) {
  let categoryEvidence = null;
  for (let attempt = 0; attempt < attempts; attempt++) {
    const resolved = await resolve(page);
    const row = resolved.categories.find(item => item.name === category);
    categoryEvidence = { status: row?.status || 'not_found',
      candidate_count: row?.candidate_count || 0, visible_match_count: row?.visible_match_count || 0,
      frame_count: resolved.frames.length };
    const matches = [];
    if (row?.status === 'available' && row.action?.kind === 'more_control'
        && isBound({page,frame:row.action.frame})) matches.push({page,frame:row.action.frame});
    for (const candidate of resolved.frames) {
      if (candidate.bound && isBound({page,frame:candidate.frame})
          && await recognizedList(candidate) === category) matches.push({page,frame:candidate.frame});
    }
    const unique = matches.filter((item,index) => matches.findIndex(other => other.frame === item.frame) === index);
    if (unique.length > 1 || row?.status === 'entry_locator_stale_or_ambiguous')
      return {error:'entry_locator_stale_or_ambiguous',stage:'page_binding',category_evidence:categoryEvidence};
    if (unique.length === 1) return {source:unique[0],category_evidence:categoryEvidence};
    if (attempt + 1 < attempts) await page.waitForTimeout(200);
  }
  return {error:'entry_target_not_found',stage:'category_candidates',category_evidence:categoryEvidence};
}
