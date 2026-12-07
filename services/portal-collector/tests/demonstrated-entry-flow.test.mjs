import test from 'node:test';
import assert from 'node:assert/strict';
import { replayDemonstratedEntry } from '../src/demonstrated-entry.mjs';

const binding = { page: { identity: 'same-page' }, frame: { identity: 'same-frame' } };

test('replays only on the discovered page/frame and returns a sanitized list receipt', async () => {
  let discoveryCalls = 0;
  let openerCalls = 0;
  const result = await replayDemonstratedEntry({
    discover: async () => {
      discoveryCalls++;
      return {
        binding,
        stage: 'page_binding',
        evidence: { identity: 'confirmed', candidate_count: 1, page_frame_bound: true,
          uia_probe: 'not_run', invoke_attempted: false },
        categories: [{ name: '校发通知', status: 'available' }]
      };
    },
    openCurrentPage: async receivedBinding => {
      openerCalls++;
      assert.strictEqual(receivedBinding, binding);
      return {
        stage: 'complete',
        entry_method: 'dom_normal_click',
        diagnostics: {
          ready_state: 'complete', root_count: 1, open_shadow_root_count: 1,
          scanned_node_count: 94, scan_limited: false, anchor_count: 3, button_count: 1,
          list_row_count: 3, dated_row_count: 3, semantic_row_count: 3,
          dated_semantic_row_count: 3, anchorless_dated_semantic_row_count: 0,
          date_like_leaf_count: 3, list_item_count: 3, table_row_count: 0,
          article_count: 0, role_listitem_count: 0, entry_target_count: 3,
          locatable_entry_count: 1, first_entry_locatable: true, pager_control_count: 1,
          pager_present: true, total_pages: 3, current_page: 1,
          title: 'private title', body: 'private body', url: 'https://private.invalid'
        },
        entry_evidence: { entry_target_count: 3, locatable_entry_count: 1,
          first_entry_locatable: true, first_entry_target_approved: true },
        evidence: { uia_probe: 'available', invoke_attempted: true, invoke_returned: true,
          same_page_bound: true, same_frame_bound: true }
      };
    }
  });

  assert.equal(discoveryCalls, 1);
  assert.equal(openerCalls, 1);
  assert.deepEqual(result, {
    entered: true,
    category: '校发通知',
    entry_method: 'dom_normal_click',
    stage: 'complete',
    evidence: {
      identity: 'confirmed', candidate_count: 1, page_frame_bound: true,
      uia_probe: 'available', invoke_attempted: true, invoke_returned: true,
      same_page_bound: true, same_frame_bound: true,
      list: {
        ready_state: 'complete', root_count: 1, open_shadow_root_count: 1,
        scanned_node_count: 94, scan_limited: false, anchor_count: 3, button_count: 1,
        list_row_count: 3, dated_row_count: 3, semantic_row_count: 3,
        dated_semantic_row_count: 3, anchorless_dated_semantic_row_count: 0,
        date_like_leaf_count: 3, list_item_count: 3, table_row_count: 0,
        article_count: 0, role_listitem_count: 0, entry_target_count: 3,
        locatable_entry_count: 1, first_entry_locatable: true, pager_control_count: 1,
        pager_present: true, total_pages: 3, current_page: 1
      },
      entry: { entry_target_count: 3, locatable_entry_count: 1,
        first_entry_locatable: true, first_entry_target_approved: true }
    }
  });
  assert.equal(JSON.stringify(result).includes('private'), false);
  assert.equal(JSON.stringify(result).includes('https://'), false);
});

test('reports the exact failed stage and strips page content from list parse failures', async () => {
  const result = await replayDemonstratedEntry({
    discover: async () => ({ binding, stage: 'page_binding',
      evidence: { identity: 'confirmed', candidate_count: 1, page_frame_bound: true,
        uia_probe: 'not_run', invoke_attempted: false },
      categories: [{ name: '校发通知', status: 'available' }] }),
    openCurrentPage: async () => ({ error: 'list_structure_unrecognized', stage: 'list_wait', diagnostics: {
      ready_state: 'complete', root_count: 1, open_shadow_root_count: 0,
      scanned_node_count: 83, scan_limited: false, anchor_count: 1, button_count: 2,
      list_row_count: 0, dated_row_count: 0, semantic_row_count: 43,
      dated_semantic_row_count: 31, anchorless_dated_semantic_row_count: 31,
      date_like_leaf_count: 31, list_item_count: 43, table_row_count: 0,
      article_count: 0, role_listitem_count: 0, entry_target_count: 0,
      locatable_entry_count: 0, first_entry_locatable: false, pager_control_count: 0,
      pager_present: false, total_pages: null, current_page: 1,
      transition: { new_page: false, frame_url_changed: false,
        category_control_count_changed: false, semantic_list_shape_changed: true,
        same_page_bound: true, same_frame_bound: true },
      title: 'private title', body: 'private body', url: 'https://private.invalid'
    } })
  });

  assert.equal(result.entered, false);
  assert.equal(result.reason, 'list_structure_unrecognized');
  assert.equal(result.stage, 'list_wait');
  assert.equal(result.evidence.list.dated_semantic_row_count, 31);
  assert.equal(result.evidence.list.transition.same_page_bound, true);
  assert.equal(JSON.stringify(result).includes('private'), false);
  assert.equal(JSON.stringify(result).includes('https://'), false);
});

test('does not invoke when category discovery fails before page/frame binding', async () => {
  let openerCalls = 0;
  const result = await replayDemonstratedEntry({
    discover: async () => ({ stage: 'category_candidate',
      evidence: { identity: 'confirmed', candidate_count: 0, uia_probe: 'not_run', invoke_attempted: false },
      categories: [{ name: '校发通知', status: 'portal_structure_unrecognized' }] }),
    openCurrentPage: async () => { openerCalls++; return {}; }
  });

  assert.equal(openerCalls, 0);
  assert.deepEqual(result, {
    entered: false,
    reason: 'portal_structure_unrecognized',
    stage: 'category_candidate',
    evidence: { identity: 'confirmed', candidate_count: 0,
      uia_probe: 'not_run', invoke_attempted: false }
  });
});

test('rejects ambiguous bindings and sanitized failures without leaking page details', async () => {
  const noBinding = await replayDemonstratedEntry({
    discover: async () => ({ categories: [{ name: '校发通知', status: 'available' }] }),
    openCurrentPage: async () => ({})
  });
  assert.deepEqual(noBinding, {
    entered: false, reason: 'page_frame_binding_lost', stage: 'page_binding',
    evidence: { identity: 'confirmed', candidate_count: 1 }
  });

  const openFailure = await replayDemonstratedEntry({
    discover: async () => ({ binding, categories: [{ name: '校发通知', status: 'available' }] }),
    openCurrentPage: async () => ({ error: 'private page details', stage: 'page_binding',
      title: 'private title', body: 'private body', url: 'https://private.invalid' })
  });
  assert.deepEqual(openFailure, {
    entered: false, reason: 'portal_structure_unrecognized', stage: 'page_binding'
  });
});
