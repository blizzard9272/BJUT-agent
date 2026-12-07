import test from 'node:test';
import assert from 'node:assert/strict';
import { selectUniqueBoundPage } from '../src/page-binding.mjs';

test('selects a unique page with recognized category or list structure', () => {
  assert.deepEqual(selectUniqueBoundPage([
    { identityConfirmed: false, pageBound: true, structureConfirmed: false },
    { identityConfirmed: true, pageBound: true, structureConfirmed: true },
  ]), { index: 1, reason: null });
});

test('rejects duplicate structural page bindings', () => {
  assert.deepEqual(selectUniqueBoundPage([
    { identityConfirmed: true, pageBound: true, structureConfirmed: true },
    { identityConfirmed: true, pageBound: true, structureConfirmed: true },
  ]), { index: null, reason: 'entry_locator_stale_or_ambiguous' });
});

test('uses a single authenticated but not-yet-hydrated page and rejects multiple fallbacks', () => {
  assert.deepEqual(selectUniqueBoundPage([
    { identityConfirmed: false, pageBound: true },
    { identityConfirmed: true, pageBound: true, structureConfirmed: false },
  ]), { index: 1, reason: null });
  assert.deepEqual(selectUniqueBoundPage([
    { identityConfirmed: true, pageBound: true },
    { identityConfirmed: true, pageBound: true },
  ]), { index: null, reason: 'entry_locator_stale_or_ambiguous' });
  assert.deepEqual(selectUniqueBoundPage([]), { index: null, reason: 'page_frame_binding_lost' });
});
