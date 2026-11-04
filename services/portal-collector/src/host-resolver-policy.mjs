export const HOST_RESOLVER_RULES = 'MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1';
export const PROXY_BYPASS_RULES = '<-loopback>';

export function browserNetworkArgs() {
  return [`--host-resolver-rules=${HOST_RESOLVER_RULES}`, `--proxy-bypass-list=${PROXY_BYPASS_RULES}`];
}
