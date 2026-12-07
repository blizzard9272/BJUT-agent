import crypto from 'node:crypto';
import net from 'node:net';

export const PORTAL_HOST = 'my.bjut.edu.cn';
const CAMPUS_SUFFIX = '.bjut.edu.cn';

export function normalizeCampusHost(value) {
  if (typeof value !== 'string') return null;
  const host = value.toLowerCase().replace(/\.$/, '');
  if (host.length > 253 || !/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*bjut\.edu\.cn$/.test(host)) return null;
  return host;
}

export function isCampusHost(value) {
  return normalizeCampusHost(value) !== null;
}

function ipv4Class(address) {
  if (net.isIP(address) !== 4) return null;
  const octets = address.split('.').map(Number);
  if (octets.length !== 4 || octets.some(n => !Number.isInteger(n) || n < 0 || n > 255)) return null;
  const [a, b, c] = octets;
  if (a === 0 || a === 127 || a >= 224 || (a === 169 && b === 254)
      || (a === 100 && b >= 64 && b <= 127)
      || (a === 192 && ((b === 0 && (c === 0 || c === 2)) || (b === 88 && c === 99)
        || (b === 51 && c === 100)))
      || (a === 198 && (b === 18 || b === 19 || (b === 51 && c === 100)))
      || (a === 203 && b === 0 && c === 113)) return null;
  if (a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168)) return 'private';
  return 'public';
}

export function addressClass(address) {
  if (typeof address !== 'string') return null;
  const family = net.isIP(address);
  if (family === 4) return ipv4Class(address);
  if (family !== 6) return null;
  const value = address.toLowerCase();
  if (value === '::' || value === '::1' || value.startsWith('::ffff:')
      || value.startsWith('fe8') || value.startsWith('fe9') || value.startsWith('fea')
      || value.startsWith('feb') || value.startsWith('ff') || value.startsWith('2001:db8:')) return null;
  if (value.startsWith('fc') || value.startsWith('fd')) return 'private';
  if (value.startsWith('2') || value.startsWith('3')) return 'public';
  return null;
}

export function isUsableCampusAddress(address) {
  return addressClass(address) !== null;
}

function canonicalPayload({ host, protocol, port, addresses }) {
  const normalizedHost = normalizeCampusHost(host);
  if (!normalizedHost || protocol !== 'https' || Number(port) !== 443
      || !Array.isArray(addresses) || addresses.length < 1 || addresses.length > 32) return null;
  const normalizedAddresses = [...new Set(addresses.map(value => typeof value === 'string' ? value.toLowerCase() : ''))].sort();
  if (normalizedAddresses.length !== addresses.length || normalizedAddresses.some(value => !isUsableCampusAddress(value))) return null;
  return { host: normalizedHost, protocol: 'https', port: 443, addresses: normalizedAddresses };
}

export function makeDestination(value) {
  const payload = canonicalPayload(value);
  if (!payload) return null;
  const destination_id = crypto.createHash('sha256').update(JSON.stringify(payload)).digest('hex');
  return { ...payload, destination_id, address_classes: payload.addresses.map(addressClass) };
}

export function evaluateCampusImageDestination({ host, protocol = 'https', port = 443, addresses = [] } = {}) {
  const normalizedHost = normalizeCampusHost(host);
  if (!normalizedHost || String(protocol || '').toLowerCase() !== 'https' || Number(port) !== 443) {
    return { candidate: null, approved: false, reason: 'destination_scope_denied' };
  }
  const uniqueAddresses = [...new Set(
    (Array.isArray(addresses) ? addresses : [])
      .map(value => (typeof value === 'string' ? value.trim().toLowerCase() : ''))
      .filter(Boolean),
  )];
  const candidate = makeDestination({
    host: normalizedHost,
    protocol: 'https',
    port: 443,
    addresses: uniqueAddresses,
  });
  if (!candidate) {
    return { candidate: null, approved: false, reason: 'destination_address_unsafe' };
  }
  return { candidate, approved: true, reason: null, ephemeral: true };
}

export function normalizeApprovedDestination(value) {
  const candidate = makeDestination(value || {});
  if (!candidate || value.destination_id !== candidate.destination_id) return null;
  return candidate;
}

export function destinationApproved(candidate, approved) {
  if (!candidate || !approved || !candidate.destination_id) return false;
  const existing = approved.get(candidate.destination_id);
  return Boolean(existing && existing.host === candidate.host && existing.protocol === candidate.protocol
    && existing.port === candidate.port && JSON.stringify(existing.addresses) === JSON.stringify(candidate.addresses));
}

export function readDestinationPolicy(value) {
  const legacyHosts = [];
  const destinations = new Map();
  if (!value || typeof value !== 'object') return { legacyHosts, destinations };
  if (value.version === 1 && Array.isArray(value.origins)) {
    for (const host of value.origins) {
      const normalized = normalizeCampusHost(host);
      if (normalized && !legacyHosts.includes(normalized)) legacyHosts.push(normalized);
    }
  }
  if (value.version === 2 && Array.isArray(value.destinations)) {
    for (const row of value.destinations) {
      const normalized = normalizeApprovedDestination(row);
      if (normalized) destinations.set(normalized.destination_id, normalized);
    }
    if (Array.isArray(value.legacy_origins)) {
      for (const host of value.legacy_origins) {
        const normalized = normalizeCampusHost(host);
        if (normalized && !legacyHosts.includes(normalized)) legacyHosts.push(normalized);
      }
    }
  }
  return { legacyHosts, destinations };
}
