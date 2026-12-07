import { test } from 'node:test';
import assert from 'node:assert/strict';
import { requestLimit } from '../src/runtime-budget.mjs';
test('invalid limits cannot turn a bounded navigation into an unlimited one', () => {
  for (const value of [NaN, Infinity, '60', null, 0, -1, 1.5, 10001])
    assert.throws(() => requestLimit(value), error => error.code === 'request_limit');
  assert.equal(requestLimit(60), 60);
  assert.equal(requestLimit(undefined), 400);
});
