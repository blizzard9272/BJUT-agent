import test from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import {deferredEntryDecision} from '../src/gap-policy.mjs';

test('a retained unique gap is deferred without deferring unrelated material',()=>{
  const rows=[{title:'Synthetic gap'},{title:'Synthetic ordinary notice'}];
  const digest=crypto.createHash('sha256').update(rows[0].title).digest('hex');
  assert.equal(deferredEntryDecision(rows,rows[0],[digest]),'defer');
  assert.equal(deferredEntryDecision(rows,rows[1],[digest]),'read');
  assert.equal(deferredEntryDecision(rows,rows[0],[]),'read');
});
test('duplicate gap titles do not silently exclude an ambiguous notice',()=>{
  const rows=[{title:'Synthetic duplicate'},{title:'Synthetic duplicate'}];
  const digest=crypto.createHash('sha256').update(rows[0].title).digest('hex');
  assert.equal(deferredEntryDecision(rows,rows[0],[digest]),'ambiguous');
});
