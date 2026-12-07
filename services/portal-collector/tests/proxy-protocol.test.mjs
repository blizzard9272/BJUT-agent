import test from 'node:test';
import assert from 'node:assert/strict';
import { parseConnectHead, proxyResponse } from '../src/proxy-protocol.mjs';

test('proxy challenges CONNECT without credentials using HTTP 407', () => {
  const result = parseConnectHead('CONNECT my.bjut.edu.cn:443 HTTP/1.1\r\nHost: my.bjut.edu.cn:443', 'synthetic-token');
  assert.equal(result.ok, false);
  assert.equal(result.status, 407);
  const response = proxyResponse(result.status, result.phrase);
  assert.match(response, /^HTTP\/1\.1 407 Proxy Authentication Required/);
  assert.match(response, /Proxy-Authenticate: Basic realm="P3\.3 Local Portal"/);
  assert.doesNotMatch(response, /synthetic-token/);
});

test('proxy accepts the configured Basic response without exposing its credential', () => {
  const token = 'synthetic-token';
  const credential = Buffer.from(`p33:${token}`).toString('base64');
  const result = parseConnectHead(`CONNECT lgn.bjut.edu.cn:443 HTTP/1.1\r\nProxy-Authorization: Basic ${credential}`, token);
  assert.equal(result.ok, true);
  assert.deepEqual(result.destination, { host: 'lgn.bjut.edu.cn', protocol: 'https', port: 443 });
  assert.equal(JSON.stringify(result).includes(token), false);
});

test('proxy rejects wrong credentials with another 407 and blocks out-of-scope CONNECT', () => {
  const wrong = parseConnectHead(`CONNECT my.bjut.edu.cn:443 HTTP/1.1\r\nProxy-Authorization: Basic ${Buffer.from('p33:wrong').toString('base64')}`, 'synthetic-token');
  assert.equal(wrong.status, 407);
  const external = parseConnectHead(`CONNECT internal.example.org:443 HTTP/1.1\r\nProxy-Authorization: Basic ${Buffer.from('p33:synthetic-token').toString('base64')}`, 'synthetic-token');
  assert.equal(external.status, 403);
  assert.equal(external.reason, 'destination_scope_denied');
});

test('proxy rejects duplicate authorization headers without returning credential material', () => {
  const credential = Buffer.from('p33:synthetic-token').toString('base64');
  const result = parseConnectHead(`CONNECT my.bjut.edu.cn:443 HTTP/1.1\r\nProxy-Authorization: Basic ${credential}\r\nProxy-Authorization: Basic ${credential}`, 'synthetic-token');
  assert.equal(result.status, 407);
  assert.equal(JSON.stringify(result).includes(credential), false);
});
