import assert from 'node:assert/strict';
import test from 'node:test';
import { browserNetworkArgs, HOST_RESOLVER_RULES, PROXY_BYPASS_RULES } from '../src/host-resolver-policy.mjs';

test('only the exact local proxy address is exempt from blocked host resolution', () => {
  assert.match(HOST_RESOLVER_RULES, /^MAP \* ~NOTFOUND/);
  assert.match(HOST_RESOLVER_RULES, /EXCLUDE localhost/);
  assert.match(HOST_RESOLVER_RULES, /EXCLUDE 127\.0\.0\.1/);
  assert.doesNotMatch(HOST_RESOLVER_RULES, /EXCLUDE (?:127\.0\.0\.0\/8|10\.|172\.|192\.168\.)/);
  assert.equal(PROXY_BYPASS_RULES, '<-loopback>');
  assert.equal(browserNetworkArgs().length, 2);
});
