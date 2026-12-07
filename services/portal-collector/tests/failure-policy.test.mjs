import test from 'node:test';
import assert from 'node:assert/strict';
import { classifyNavigationFailure } from '../src/failure-policy.mjs';

test('transport failures stay separate from portal login state', () => {
  const cases = [
    ['net::ERR_PROXY_AUTH_REQUESTED', 'proxy_authentication_failed'],
    ['net::ERR_PROXY_CONNECTION_FAILED', 'proxy_connection_failed'],
    ['net::ERR_TUNNEL_CONNECTION_FAILED', 'proxy_tunnel_failed'],
    ['net::ERR_NAME_NOT_RESOLVED', 'dns_resolution_failed'],
    ['net::ERR_TIMED_OUT', 'navigation_timeout'],
    ['net::ERR_CERT_AUTHORITY_INVALID', 'tls_certificate_invalid'],
    ['net::ERR_CONNECTION_REFUSED', 'destination_connect_failed'],
    ['net::ERR_BLOCKED_BY_CLIENT', 'unverified_destination_blocked'],
    ['unexpected', 'navigation_failed'],
  ];
  for (const [input, expected] of cases) assert.equal(classifyNavigationFailure(input), expected);
  assert.equal(cases.some(([, code]) => code === 'login_required'), false);
});
