import test from 'node:test';
import assert from 'node:assert/strict';
import { PORTAL_HOST, isCampusHost, makeDestination, destinationApproved,
  readDestinationPolicy, addressClass, evaluateCampusImageDestination } from '../src/destination-policy.mjs';

test('campus hostname matching is exact to the campus DNS suffix', () => {
  assert.equal(PORTAL_HOST, 'my.bjut.edu.cn');
  assert.equal(isCampusHost('lgn.bjut.edu.cn'), true);
  assert.equal(isCampusHost('bjut.edu.cn.example.org'), false);
  assert.equal(isCampusHost('my.bjut.edu.cn.attacker.invalid'), false);
  assert.equal(isCampusHost('MY.BJUT.EDU.CN'), true);
});

test('RFC1918 campus address is a candidate but is never trusted without exact approval', () => {
  const candidate = makeDestination({ host: 'my.bjut.edu.cn', protocol: 'https', port: 443,
    addresses: ['172.21.96.235'] });
  assert.equal(addressClass('172.21.96.235'), 'private');
  assert.ok(candidate);
  assert.equal(destinationApproved(candidate, new Map()), false);
  const approved = new Map([[candidate.destination_id, candidate]]);
  assert.equal(destinationApproved(candidate, approved), true);
});

test('an approval binds the exact host, scheme, port, and complete address set', () => {
  const approved = makeDestination({ host: 'my.bjut.edu.cn', protocol: 'https', port: 443,
    addresses: ['172.21.96.235'] });
  const map = new Map([[approved.destination_id, approved]]);
  assert.equal(destinationApproved(makeDestination({ ...approved, addresses: ['172.21.96.236'] }), map), false);
  assert.equal(makeDestination({ ...approved, host: 'other.bjut.edu.cn' }).destination_id === approved.destination_id, false);
  assert.equal(makeDestination({ ...approved, protocol: 'http' }), null);
  assert.equal(makeDestination({ ...approved, port: 80 }), null);
});

test('loopback, link-local, multicast, documentation and non-campus addresses stay blocked', () => {
  for (const address of ['127.0.0.1', '169.254.1.2', '224.0.0.1', '192.0.2.10', '198.51.100.10', '203.0.113.2', '::1', 'fe80::1', 'ff02::1', '2001:db8::1']) {
    assert.equal(makeDestination({ host: 'my.bjut.edu.cn', protocol: 'https', port: 443, addresses: [address] }), null, address);
  }
  assert.equal(makeDestination({ host: 'portal.example.org', protocol: 'https', port: 443, addresses: ['172.21.96.235'] }), null);
});

test('legacy host-only approvals are retained as legacy metadata but grant no network access', () => {
  const value = readDestinationPolicy({ version: 1, origins: ['my.bjut.edu.cn', 'lgn.bjut.edu.cn'] });
  assert.deepEqual(value.legacyHosts.sort(), ['lgn.bjut.edu.cn', 'my.bjut.edu.cn']);
  assert.equal(value.destinations.size, 0);
});

test('invalid or empty address sets cannot create an approval candidate', () => {
  for (const addresses of [[], ['127.0.0.1'], ['172.21.96.235', '169.254.1.2'], ['172.21.96.235', '172.21.96.235']]) {
    assert.equal(makeDestination({ host: 'my.bjut.edu.cn', protocol: 'https', port: 443, addresses }), null);
  }
});

test('campus image destination helper auto-approves campus subdomains ephemerally and rejects unsafe targets', () => {
  const okPrivate = evaluateCampusImageDestination({
    host: 'CAUP.BJUT.EDU.CN',
    protocol: 'https',
    port: 443,
    addresses: ['172.21.96.18', '172.21.96.18'],
  });
  assert.equal(okPrivate.approved, true);
  assert.equal(okPrivate.ephemeral, true);
  assert.equal(okPrivate.reason, null);
  assert.equal(okPrivate.candidate.host, 'caup.bjut.edu.cn');
  assert.deepEqual(okPrivate.candidate.addresses, ['172.21.96.18']);
  // Ephemeral approval never grants persistent policy trust on its own.
  assert.equal(destinationApproved(okPrivate.candidate, new Map()), false);

  const okPublic = evaluateCampusImageDestination({
    host: 'news.bjut.edu.cn',
    protocol: 'https',
    port: 443,
    addresses: ['202.112.78.10'],
  });
  assert.equal(okPublic.approved, true);

  for (const badHost of ['cdn.example.com', 'caup.bjut.edu.cn.evil.com', 'localhost']) {
    const res = evaluateCampusImageDestination({ host: badHost, protocol: 'https', port: 443, addresses: ['202.112.78.10'] });
    assert.equal(res.approved, false);
    assert.equal(res.reason, 'destination_scope_denied');
  }
  assert.equal(evaluateCampusImageDestination({ host: 'caup.bjut.edu.cn', protocol: 'http', port: 80, addresses: ['172.21.96.18'] }).reason, 'destination_scope_denied');
  assert.equal(evaluateCampusImageDestination({ host: 'caup.bjut.edu.cn', protocol: 'https', port: 8443, addresses: ['172.21.96.18'] }).reason, 'destination_scope_denied');

  for (const badAddrs of [[], ['127.0.0.1'], ['169.254.169.254'], ['::1'], ['fe80::1'], ['172.21.96.18', '127.0.0.1']]) {
    const res = evaluateCampusImageDestination({ host: 'caup.bjut.edu.cn', protocol: 'https', port: 443, addresses: badAddrs });
    assert.equal(res.approved, false);
    assert.equal(res.reason, 'destination_address_unsafe');
  }
});
