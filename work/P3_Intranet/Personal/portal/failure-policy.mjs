export function classifyNavigationFailure(errorText = '') {
  const value = String(errorText).toUpperCase();
  if (/ERR_PROXY_AUTH/.test(value)) return 'proxy_authentication_failed';
  if (/ERR_CERT|ERR_PROXY_CERTIFICATE_INVALID/.test(value)) return 'tls_certificate_invalid';
  if (/ERR_PROXY_CONNECTION_FAILED|ERR_NO_SUPPORTED_PROXIES/.test(value)) return 'proxy_connection_failed';
  if (/ERR_TUNNEL_CONNECTION_FAILED/.test(value)) return 'proxy_tunnel_failed';
  if (/ERR_NAME_NOT_RESOLVED|ERR_NAME_RESOLUTION_FAILED/.test(value)) return 'dns_resolution_failed';
  if (/ERR_TIMED_OUT|ERR_CONNECTION_TIMED_OUT/.test(value)) return 'navigation_timeout';
  if (/ERR_BLOCKED_BY_CLIENT/.test(value)) return 'unverified_destination_blocked';
  if (/ERR_CONNECTION_REFUSED|ERR_CONNECTION_RESET|ERR_CONNECTION_CLOSED|ERR_ADDRESS_UNREACHABLE/.test(value)) return 'destination_connect_failed';
  return 'navigation_failed';
}
