import crypto from 'node:crypto';
import net from 'node:net';
import { isCampusHost } from './destination-policy.mjs';

export function proxyResponse(status, phrase) {
  const challenge = status === 407
    ? 'Proxy-Authenticate: Basic realm="P3.3 Local Portal", charset="UTF-8"\r\n' : '';
  return `HTTP/1.1 ${status} ${phrase}\r\n${challenge}Proxy-Agent: P33-local\r\nConnection: close\r\nContent-Length: 0\r\n\r\n`;
}

export function parseConnectAuthority(value) {
  if (typeof value !== 'string') return null;
  const match = value.match(/^([^:\[\]]+|\[([0-9a-f:.]+)\]):(\d{1,5})$/i);
  if (!match) return null;
  const host = (match[2] || match[1]).toLowerCase().replace(/\.$/, '');
  const port = Number(match[3]);
  if (!isCampusHost(host) || port !== 443 || net.isIP(host)) return null;
  return { host, protocol: 'https', port };
}

export function parseConnectHead(head, token) {
  if (typeof head !== 'string' || head.length > 8192 || typeof token !== 'string' || !token) {
    return { ok: false, status: 400, phrase: 'Bad Request', reason: 'proxy_request_invalid' };
  }
  const lines = head.split('\r\n');
  const request = lines.shift()?.match(/^CONNECT ([^\s]+) HTTP\/1\.[01]$/i);
  if (!request) return { ok: false, status: 400, phrase: 'Bad Request', reason: 'proxy_request_invalid' };
  const authLines = lines.filter(line => /^proxy-authorization:/i.test(line));
  if (authLines.length !== 1) return { ok: false, status: 407, phrase: 'Proxy Authentication Required', reason: 'proxy_authentication_required' };
  const auth = authLines[0].match(/^proxy-authorization:\s*Basic\s+([A-Za-z0-9+/]+={0,2})\s*$/i)?.[1];
  if (!auth) return { ok: false, status: 407, phrase: 'Proxy Authentication Required', reason: 'proxy_authentication_required' };
  const expected = Buffer.from(`p33:${token}`, 'utf8');
  let supplied;
  try { supplied = Buffer.from(auth, 'base64'); } catch { supplied = Buffer.alloc(0); }
  if (!supplied.length || supplied.length !== expected.length || !crypto.timingSafeEqual(supplied, expected)) {
    return { ok: false, status: 407, phrase: 'Proxy Authentication Required', reason: 'proxy_authentication_required' };
  }
  const destination = parseConnectAuthority(request[1]);
  if (!destination) return { ok: false, status: 403, phrase: 'Forbidden', reason: 'destination_scope_denied' };
  return { ok: true, destination };
}
