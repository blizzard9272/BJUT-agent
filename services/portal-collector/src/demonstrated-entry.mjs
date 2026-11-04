import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';

const execFileAsync = promisify(execFile);
const helperPath = fileURLToPath(new URL('../runs/invoke-demonstrated-entry.ps1', import.meta.url));
const reasonCodes = new Set([
  'dedicated_window_not_unique', 'school_label_unavailable', 'school_label_not_unique',
  'school_label_not_visible', 'demonstrated_container_unavailable',
  'demonstrated_control_unavailable', 'demonstrated_control_not_unique',
  'demonstrated_control_not_visible', 'invoke_pattern_unavailable', 'invoke_failed'
]);
const entryFailureCodes = new Set([
  'not_actionable', 'not_found', 'destination_unverified', 'destination_scope_denied',
  'action_unverified', 'portal_structure_unrecognized', 'login_required',
  'unverified_destination_blocked', 'list_structure_unrecognized', 'list_scan_limited',
  'page_frame_binding_lost', 'entry_target_not_found', 'normal_click_failed',
  'entry_locator_stale_or_ambiguous'
]);
const stageCodes = new Set([
  'identity', 'category_candidate', 'page_binding', 'uia_probe',
  'invoke', 'more_candidate', 'more_click', 'list_wait', 'list_parse', 'complete'
]);
const diagnosticCounts = [
  'root_count', 'open_shadow_root_count', 'scanned_node_count', 'anchor_count', 'button_count',
  'list_row_count', 'dated_row_count', 'semantic_row_count', 'dated_semantic_row_count',
  'anchorless_dated_semantic_row_count', 'date_like_leaf_count', 'list_item_count',
  'table_row_count', 'article_count', 'role_listitem_count', 'entry_target_count',
  'locatable_entry_count', 'pager_control_count', 'total_pages', 'current_page'
];

function sanitizeListDiagnostics(value) {
  if (!value || typeof value !== 'object') return undefined;
  const result = {};
  for (const key of diagnosticCounts) {
    const count = value[key];
    if (Number.isInteger(count) && count >= 0) result[key] = count;
  }
  for (const key of ['pager_present', 'login_like', 'scan_limited', 'first_entry_locatable']) {
    if (typeof value[key] === 'boolean') result[key] = value[key];
  }
  if (typeof value.ready_state === 'string' && ['loading', 'interactive', 'complete'].includes(value.ready_state)) {
    result.ready_state = value.ready_state;
  }
  if (value.transition && typeof value.transition === 'object') {
    result.transition = {};
    for (const key of [
      'new_page', 'frame_url_changed', 'category_control_count_changed',
      'semantic_list_shape_changed', 'same_page_bound', 'same_frame_bound'
    ]) {
      if (typeof value.transition[key] === 'boolean') result.transition[key] = value.transition[key];
    }
  }
  return Object.keys(result).length ? result : undefined;
}

function sanitizeEvidence(value) {
  if (!value || typeof value !== 'object') return undefined;
  const result = {};
  if (['confirmed', 'failed', 'unknown'].includes(value.identity)) result.identity = value.identity;
  for (const key of ['candidate_count']) {
    if (Number.isInteger(value[key]) && value[key] >= 0) result[key] = value[key];
  }
  for (const key of [
    'page_frame_bound', 'invoke_attempted', 'invoke_returned',
    'same_page_bound', 'same_frame_bound', 'normal_click_performed'
  ]) {
    if (typeof value[key] === 'boolean') result[key] = value[key];
  }
  if (['not_run', 'available', 'unavailable'].includes(value.uia_probe)) result.uia_probe = value.uia_probe;
  const list = sanitizeListDiagnostics(value.list);
  if (list) result.list = list;
  const entry = value.entry;
  if (entry && typeof entry === 'object') {
    result.entry = {};
    for (const key of ['entry_target_count', 'locatable_entry_count']) {
      if (Number.isInteger(entry[key]) && entry[key] >= 0) result.entry[key] = entry[key];
    }
    for (const key of ['first_entry_locatable', 'first_entry_target_approved', 'first_script_entry_locatable']) {
      if (typeof entry[key] === 'boolean') result.entry[key] = entry[key];
    }
  }
  return Object.keys(result).length ? result : undefined;
}

async function executePowerShell(invoke) {
  if (process.platform !== 'win32') return { available: false, invoked: false, reason: 'uia_unavailable' };
  const args = ['-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', helperPath];
  if (invoke) args.push('-Invoke');
  try {
    const { stdout } = await execFileAsync('pwsh.exe', args, {
      windowsHide: true, timeout: 12000, maxBuffer: 32768, encoding: 'utf8'
    });
    const line = String(stdout || '').trim().split(/\r?\n/).at(-1) || '';
    return JSON.parse(line);
  } catch {
    return { available: false, invoked: false, reason: 'uia_action_unavailable' };
  }
}

export function validateDemonstratedEntryProbe(result) {
  const valid = result && result.available === true
    && result.school_label_count === 1
    && result.more_control_count === 1
    && result.paired_in_same_list_item === true
    && result.target_control_type === 'ControlType.Group'
    && result.invoke_supported === true
    && result.target_enabled === true
    && result.target_visible === true;
  return { available: Boolean(valid), reason: valid ? null
    : reasonCodes.has(result?.reason) ? result.reason : 'uia_action_unavailable' };
}

async function runDemonstratedMore(invoke, execute = executePowerShell) {
  let result;
  try { result = await execute(invoke); }
  catch { result = { available: false, invoked: false, reason: 'uia_action_unavailable' }; }
  const validated = validateDemonstratedEntryProbe(result);
  const invoked = invoke && validated.available && result.invoked === true;
  return {
    available: validated.available,
    invoked,
    reason: validated.reason || (invoke && !invoked ? 'invoke_failed' : null)
  };
}

export function probeDemonstratedMore(execute) {
  return runDemonstratedMore(false, execute);
}

export function invokeDemonstratedMore(execute) {
  return runDemonstratedMore(true, execute);
}

export async function replayDemonstratedEntry({ discover, openCurrentPage }) {
  let result;
  try {
    result = await discover();
  } catch {
    return {
      entered: false, reason: 'portal_structure_unrecognized', stage: 'identity',
      evidence: { identity: 'unknown', candidate_count: 0, uia_probe: 'not_run', invoke_attempted: false }
    };
  }

  let evidence = { ...(result?.evidence || {}) };
  const category = result?.categories?.find(item => item?.name === '校发通知');
  if (category?.status !== 'available') {
    const reason = category?.status;
    const failureEvidence = sanitizeEvidence(evidence) || {
      identity: 'unknown', candidate_count: 0, uia_probe: 'not_run', invoke_attempted: false
    };
    return {
      entered: false,
      reason: entryFailureCodes.has(reason) ? reason : 'portal_structure_unrecognized',
      stage: stageCodes.has(result?.stage) ? result.stage : 'category_candidate',
      evidence: failureEvidence
    };
  }
  if (!result.binding) {
    return {
      entered: false, reason: 'page_frame_binding_lost', stage: 'page_binding',
      evidence: sanitizeEvidence(evidence) || { identity: 'confirmed', candidate_count: 1 }
    };
  }

  let opened;
  try {
    opened = await openCurrentPage(result.binding);
  } catch {
    opened = { error: 'portal_structure_unrecognized', stage: 'page_binding' };
  }
  const openedDiagnostics = sanitizeListDiagnostics(opened?.diagnostics);
  if (opened?.error) {
    evidence = {
      ...evidence,
      ...(opened.evidence || {}),
      ...(openedDiagnostics ? { list: openedDiagnostics } : {})
    };
    const safeEvidence = sanitizeEvidence(evidence);
    return {
      entered: false,
      reason: entryFailureCodes.has(opened.error) ? opened.error : 'portal_structure_unrecognized',
      stage: stageCodes.has(opened.stage) ? opened.stage : 'list_parse',
      ...(safeEvidence ? { evidence: safeEvidence } : {})
    };
  }
  if (opened?.already_on_list) {
    evidence = {
      ...evidence,
      ...(openedDiagnostics ? { list: openedDiagnostics } : {}),
      entry: opened.entry_evidence || {}
    };
    return {
      entered: false, reason: 'already_on_list', stage: 'list_parse',
      evidence: sanitizeEvidence(evidence) || {}
    };
  }

  evidence = {
    ...evidence,
    ...(opened?.evidence || {}),
    ...(openedDiagnostics ? { list: openedDiagnostics } : {}),
    entry: opened?.entry_evidence || {}
  };
  const safeEvidence = sanitizeEvidence(evidence);
  if (!opened?.stage || opened.stage !== 'complete' || !opened?.entry_evidence?.first_entry_locatable
      || !(opened?.entry_evidence?.first_entry_target_approved
           || opened?.entry_evidence?.first_script_entry_locatable === true)) {
    return {
      entered: false, reason: 'entry_target_not_found', stage: 'list_parse',
      ...(safeEvidence ? { evidence: safeEvidence } : {})
    };
  }
  return {
    entered: true,
    category: '校发通知',
    entry_method: opened.entry_method === 'dom_normal_click' ? 'dom_normal_click' : 'demonstrated_uia_invoke',
    stage: 'complete',
    evidence: safeEvidence || {}
  };
}
