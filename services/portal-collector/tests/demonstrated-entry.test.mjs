import test from 'node:test';
import assert from 'node:assert/strict';
import { invokeDemonstratedMore, probeDemonstratedMore } from '../src/demonstrated-entry.mjs';

const validProbe = {
  available: true,
  invoked: false,
  reason: 'ready',
  school_label_count: 1,
  more_control_count: 1,
  paired_in_same_list_item: true,
  target_control_type: 'ControlType.Group',
  invoke_supported: true,
  target_enabled: true,
  target_visible: true
};

test('probes only a unique visible demonstrated More control with UIA Invoke', async () => {
  const result = await probeDemonstratedMore(async invoke => {
    assert.equal(invoke, false);
    return validProbe;
  });
  assert.deepEqual(result, { available: true, invoked: false, reason: null });
});

test('invokes the unique paired UIA Group and returns a sanitized receipt', async () => {
  const result = await invokeDemonstratedMore(async invoke => {
    assert.equal(invoke, true);
    return { ...validProbe, invoked: true, reason: 'invoked' };
  });
  assert.deepEqual(result, { available: true, invoked: true, reason: null });
});

test('rejects duplicate, unpaired, hidden, disabled, or non-invokable controls', async t => {
  const cases = [
    ['duplicate label', { school_label_count: 2 }],
    ['duplicate More control', { more_control_count: 2 }],
    ['unpaired control', { paired_in_same_list_item: false }],
    ['wrong action type', { target_control_type: 'ControlType.Text' }],
    ['missing Invoke', { invoke_supported: false }],
    ['disabled control', { target_enabled: false }],
    ['offscreen control', { target_visible: false }]
  ];
  for (const [name, change] of cases) {
    await t.test(name, async () => {
      const result = await invokeDemonstratedMore(async () => ({ ...validProbe, ...change, invoked: true }));
      assert.equal(result.available, false);
      assert.equal(result.invoked, false);
      assert.equal(result.reason, 'uia_action_unavailable');
    });
  }
});

test('maps helper failures to a stable code without returning error text', async () => {
  const result = await invokeDemonstratedMore(async () => { throw new Error('sensitive details'); });
  assert.deepEqual(result, { available: false, invoked: false, reason: 'uia_action_unavailable' });
});
